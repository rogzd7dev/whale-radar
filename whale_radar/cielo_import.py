"""Cielo wallet-list CSV importer for whale-radar.

Scope: imports a Cielo wallet export (columns Wallet, Label, List name,
Alerts) into whale-radar watchlist entries. whale-radar only supports
Polymarket and Hyperliquid; imported wallets are plain public addresses
for read-only monitoring on those two platforms. No other platform is
supported by this importer.

Security first (fail-closed):
- Every raw input line is scanned for secret-like material BEFORE any
  parsing. A 64-hex-character private-key pattern (also when spaces are
  interleaved), an 80-90 character base58 private-key pattern (Solana
  style), a byte-array private key (64 numbers in a row), or a 12/24-word mnemonic pattern (any letter case, with or
  without numbering or punctuation), anywhere in any column, aborts the
  whole import with SecretDetectedError. No partial result is returned.
- One exception: a column that the header identifies as a transaction
  hash column is excluded from the hex private-key check, because a
  transaction hash is not a private key. The exception applies only to
  the exact field that the importer drops: a row whose field count does
  not match the header is checked in full.
- Error messages carry only the line number and the detection kind.
  Input text is never echoed into exceptions, logs or results.
- Bad data rows never crash the import: they are collected in
  ImportResult.bad_rows with a line number and a fixed reason code
  (reason codes never embed input text).

Parsing tolerance:
- Delimiters: comma, semicolon, tab or pipe (auto-detected).
- Encodings (file loader): UTF-8, UTF-16 and cp1252 are accepted. A
  file whose encoding cannot be identified fails with a single-line
  error, never a traceback-style multi-line message.
- Header row optional. When present, header names are matched through
  the alias table and used to locate the columns, so any column order
  works. A row that contains a valid wallet address is never treated
  as a header row.
- Cielo exports often leave Label unquoted, so a label (or a list
  name) containing commas splits one row into extra fields. When a
  row has more fields than expected, the split point between Label
  and List name cannot be known, so the importer does not guess: all
  middle fields are rejoined with commas into one merged text, kept
  on the record as the label plus a dedicated merged field, the list
  name is left empty, and the record is flagged
  label_list_ambiguous=True for manual confirmation.
- Unclosed quotes fall back to a manual split with stray quote
  characters stripped; the row is still validated as usual.
"""
from __future__ import annotations

import codecs
import csv
import io
import re
from dataclasses import dataclass, field

SUPPORTED_PLATFORMS = ("polymarket", "hyperliquid")

FORMAT_STATUS = "verified against 1 real export, 4 rows checked"

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}\Z")
_HEX_RUN_RE = re.compile(r"[0-9a-fA-F]{64,}")
_BASE58_RUN_RE = re.compile(
    r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{80,90}"
    r"(?![1-9A-HJ-NP-Za-km-z])"
)
# A Solana key file is a list of 64 numbers from 0 to 255. The separator has
# exactly one way to match, so long runs of spaces cannot cause backtracking.
_BYTE_ARRAY_RE = re.compile(r"(?<!\d)(?:\d{1,3}(?:\s*[,;|]\s*|\s+)){63}\d{1,3}(?!\d)")
_ALPHA_TOKEN_RE = re.compile(r"[a-z]+")

_CANONICAL_ORDER = ("wallet", "label", "list_name", "alerts")
_HEADER_ALIASES = {
    "wallet": "wallet",
    "address": "wallet",
    "wallet address": "wallet",
    "public address": "wallet",
    "tracked wallet": "wallet",
    "label": "label",
    "name": "label",
    "list name": "list_name",
    "list": "list_name",
    "alerts": "alerts",
    "alert": "alerts",
}
_TX_HASH_ALIASES = {
    "txhash",
    "tx hash",
    "tx",
    "txid",
    "tx id",
    "hash",
    "transaction",
    "transaction hash",
}
_MNEMONIC_MIN_RUN = 12


class SecretDetectedError(ValueError):
    """Raised when secret-like material is found in the input.

    Carries only the 1-based line number and the detection kind
    ("private_key" or "mnemonic"). Never carries input text.
    """

    def __init__(self, line_no: int, kind: str):
        self.line_no = line_no
        self.kind = kind
        super().__init__(
            "secret-like material detected at line "
            + str(line_no)
            + ": kind="
            + kind
            + "; import aborted, no records returned"
        )


@dataclass
class CieloWallet:
    """One imported watchlist entry (public address only)."""

    wallet: str  # normalized lowercase EVM address
    label: str = ""
    list_name: str = ""
    alerts: str = ""
    # Set only when an over-long row forced Label and List name to be
    # kept as one merged text (see module docstring).
    label_list_merged: str = ""
    label_list_ambiguous: bool = False

    def to_dict(self) -> dict:
        out = {
            "wallet": self.wallet,
            "label": self.label,
            "list_name": self.list_name,
            "alerts": self.alerts,
        }
        if self.label_list_ambiguous:
            out["label_list_merged"] = self.label_list_merged
            out["label_list_ambiguous"] = True
        return out


@dataclass
class BadRow:
    """A row that could not be imported. Reason is a fixed code only."""

    line_no: int
    reason: str  # e.g. "invalid_wallet_address", "duplicate_wallet"


@dataclass
class ImportResult:
    records: list = field(default_factory=list)  # list[CieloWallet]
    bad_rows: list = field(default_factory=list)  # list[BadRow]


def _detect_secret_kind(line: str, hex_view: str = None):
    """Return "private_key", "mnemonic" or None for one raw line.

    hex_view, when given, is the line with any identified transaction
    hash column blanked out; it is used only for the hex check.
    """
    if hex_view is None:
        hex_view = line
    if _HEX_RUN_RE.search(hex_view):
        return "private_key"
    # Hex with interleaved spaces: remove spaces/tabs and re-check.
    despaced = hex_view.replace(" ", "").replace("\t", "")
    if _HEX_RUN_RE.search(despaced):
        return "private_key"
    if _BASE58_RUN_RE.search(line) or _BYTE_ARRAY_RE.search(line):
        return "private_key"
    # Mnemonic: normalize case, drop numbering and punctuation by
    # extracting plain letter tokens, then look for a run of short
    # alphabetic words.
    run = 0
    for token in _ALPHA_TOKEN_RE.findall(line.lower()):
        if 3 <= len(token) <= 8:
            run += 1
            if run >= _MNEMONIC_MIN_RUN:
                return "mnemonic"
        else:
            run = 0
    return None


def _tx_hash_column(lines):
    """Return (delimiter, column index, column count) of the tx-hash column.

    Returns None when the first content line is not a usable header
    naming a transaction hash column.
    """
    first = next((raw for raw in lines if raw.strip()), "")
    delimiter = _detect_delimiter(first)
    fields, _fb = _split_line(first, delimiter)
    if _is_header(fields) and "tx_hash" in _header_order(fields):
        return delimiter, _header_order(fields).index("tx_hash"), len(fields)
    return None


def scan_text_for_secrets(text: str) -> None:
    """Scan every line; raise SecretDetectedError on the first hit."""
    lines = text.splitlines()
    tx = _tx_hash_column(lines)
    for line_no, line in enumerate(lines, start=1):
        hex_view = line
        if tx is not None:
            delimiter, tx_idx, width = tx
            # Split exactly as the importer does. If a stray delimiter
            # shifted the columns, the exempt field is unknown: check all.
            fields, _fb = _split_line(line, delimiter)
            if len(fields) == width:
                hex_view = delimiter.join(fields[:tx_idx] + [""] + fields[tx_idx + 1:])
        kind = _detect_secret_kind(line, hex_view)
        if kind is not None:
            raise SecretDetectedError(line_no, kind)


def _detect_delimiter(first_line: str) -> str:
    if "\t" in first_line:
        return "\t"
    candidates = (";", "|", ",")
    best = max(candidates, key=lambda d: first_line.count(d))
    if first_line.count(best) == 0:
        return ","
    return best


def _split_line(line: str, delimiter: str):
    """Split one physical line into fields.

    Returns (fields, used_fallback). Unbalanced quotes or a strict csv
    error fall back to a manual split with stray quotes stripped.
    """
    if line.count('"') % 2 == 1:
        raw = line.split(delimiter)
        return [f.strip().strip('"').strip() for f in raw], True
    try:
        rows = list(
            csv.reader(
                io.StringIO(line),
                delimiter=delimiter,
                quotechar='"',
                strict=True,
            )
        )
        return (rows[0] if rows else []), False
    except csv.Error:
        raw = line.split(delimiter)
        return [f.strip().strip('"').strip() for f in raw], True


def _map_header_field(name: str):
    norm = name.strip().lower()
    if norm in _HEADER_ALIASES:
        return _HEADER_ALIASES[norm]
    if norm in _TX_HASH_ALIASES:
        return "tx_hash"
    return None


def _is_header(fields) -> bool:
    if not fields:
        return False
    # A row carrying a valid wallet address is data, never a header.
    if any(_ADDRESS_RE.match(f.strip().lower()) for f in fields):
        return False
    mapped = [_map_header_field(f) for f in fields]
    return mapped.count(None) <= len(mapped) - 2 and "wallet" in mapped


def _header_order(fields):
    return [_map_header_field(f) for f in fields]


def import_cielo_csv(text: str) -> ImportResult:
    """Import Cielo CSV text. Raises SecretDetectedError (fail-closed)."""
    if not isinstance(text, str):
        raise TypeError("text must be str")
    text = text.lstrip("\ufeff")
    if "\x00" in text:
        # Tolerate UTF-16 text that was decoded with a single-byte
        # codec upstream: the payload characters survive, NULs do not
        # carry information.
        text = text.replace("\x00", "")
    # Security gate first: one secret-like line rejects the whole file.
    scan_text_for_secrets(text)

    lines = text.splitlines()
    _require_wallet_column(lines)
    result = ImportResult()
    seen_wallets = set()
    delimiter = None
    order = None
    first_content = _first_content_line(lines)

    for line_no, raw_line in enumerate(lines, start=1):
        if raw_line.strip() == "":
            continue
        if delimiter is None:
            delimiter = _detect_delimiter(raw_line)
        fields, _fallback = _split_line(raw_line, delimiter)

        if order is None and line_no == first_content and _is_header(fields):
            order = _header_order(fields)
            continue

        _import_row(fields, line_no, order, result, seen_wallets)
    return result


def _require_wallet_column(lines) -> None:
    """Refuse a header that names other known columns but no wallet column.

    Reading such a file in the default column order could silently swap
    Label and List name.
    """
    first = next((raw for raw in lines if raw.strip()), "")
    fields, _fb = _split_line(first, _detect_delimiter(first))
    if any(_ADDRESS_RE.match(f.strip().lower()) for f in fields):
        return
    mapped = _header_order(fields)
    if "wallet" not in mapped and any(m is not None for m in mapped):
        raise ValueError("header has no recognized wallet column: import aborted")


def _first_content_line(lines) -> int:
    for idx, line in enumerate(lines, start=1):
        if line.strip() != "":
            return idx
    return 1


def _import_row(fields, line_no, order, result, seen_wallets):
    fields = list(fields)
    effective = list(order) if order is not None else list(_CANONICAL_ORDER)

    if len(fields) > len(effective):
        _import_oversized_row(fields, effective, line_no, result, seen_wallets)
        return

    values = {}
    for idx, key in enumerate(effective):
        if key is None or key == "tx_hash":
            continue
        values[key] = fields[idx] if idx < len(fields) else ""

    _append_record(
        result,
        seen_wallets,
        line_no,
        values.get("wallet", ""),
        values.get("label", ""),
        values.get("list_name", ""),
        values.get("alerts", ""),
    )


def _import_oversized_row(fields, effective, line_no, result, seen_wallets):
    # More fields than columns: an unquoted comma inside Label and/or
    # List name. The split point is unknowable, so do not guess: keep
    # every middle field rejoined as one merged text and flag it.
    wallet_idx = None
    for idx, f in enumerate(fields):
        if _ADDRESS_RE.match(f.strip().lower()):
            wallet_idx = idx
            break
    if wallet_idx is None:
        result.bad_rows.append(BadRow(line_no, "invalid_wallet_address"))
        return
    alerts = ""
    alerts_idx = None
    if effective and effective[-1] == "alerts" and len(fields) - 1 != wallet_idx:
        alerts_idx = len(fields) - 1
        alerts = fields[alerts_idx]
    merged_fields = [
        f
        for idx, f in enumerate(fields)
        if idx != wallet_idx and idx != alerts_idx
    ]
    merged = ",".join(merged_fields).strip()
    _append_record(
        result,
        seen_wallets,
        line_no,
        fields[wallet_idx],
        merged,
        "",
        alerts,
        merged=merged,
        ambiguous=True,
    )


def _append_record(
    result,
    seen_wallets,
    line_no,
    wallet,
    label,
    list_name,
    alerts,
    merged="",
    ambiguous=False,
):
    wallet_norm = wallet.strip().lower()
    if not _ADDRESS_RE.match(wallet_norm):
        result.bad_rows.append(BadRow(line_no, "invalid_wallet_address"))
        return
    if wallet_norm in seen_wallets:
        result.bad_rows.append(BadRow(line_no, "duplicate_wallet"))
        return
    seen_wallets.add(wallet_norm)
    result.records.append(
        CieloWallet(
            wallet=wallet_norm,
            label=label.strip(),
            list_name=list_name.strip(),
            alerts=alerts.strip(),
            label_list_merged=merged,
            label_list_ambiguous=ambiguous,
        )
    )


def decode_cielo_bytes(data: bytes) -> str:
    """Decode file bytes as UTF-8, UTF-16 or cp1252.

    Raises a single-line ValueError when no encoding fits.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("data must be bytes")
    data = bytes(data)
    try:
        if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(
            codecs.BOM_UTF16_BE
        ):
            return data.decode("utf-16")
        if data.startswith(codecs.BOM_UTF8):
            return data.decode("utf-8-sig")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            pass
        if b"\x00" in data:
            try:
                return data.decode("utf-16")
            except UnicodeDecodeError:
                pass
        return data.decode("cp1252")
    except (UnicodeDecodeError, ValueError):
        raise ValueError(
            "unrecognized file encoding: import aborted"
        ) from None


def load_cielo_csv(path) -> ImportResult:
    """Read a Cielo CSV file (UTF-8, UTF-16 or cp1252) and import it."""
    with open(path, "rb") as fh:
        return import_cielo_csv(decode_cielo_bytes(fh.read()))
