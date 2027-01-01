"""Offline unit tests for the whale-radar Cielo CSV importer.

All fixtures are synthetic. Non-ASCII strings are built with chr() so
this file itself stays plain ASCII. The secret fixtures are obvious
fakes: a repeated deadbeef pattern and phonetic-alphabet words; they
are not real keys or mnemonics.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from whale_radar.cielo_import import (
    SecretDetectedError,
    import_cielo_csv,
    load_cielo_csv,
    scan_text_for_secrets,
)

W1 = "0x1111111111111111111111111111111111111111"
W2 = "0x2222222222222222222222222222222222222222"
W3 = "0x3333333333333333333333333333333333333333"
W4 = "0x4444444444444444444444444444444444444444"
HEADER = "Wallet,Label,List name,Alerts"

FAKE_KEY = "deadbeef" * 8  # 64 hex chars, obvious fake pattern
FAKE_KEY_0X = "0x" + "deadbeef" * 8
# Fake mnemonic-style phrases are assembled word by word so that no
# contiguous mnemonic phrase literal exists in this file. The words are
# phonetic-alphabet call signs, not wallet recovery words.
_WORDS_12 = [
    "alpha", "bravo", "charlie", "delta", "echo", "foxtrot",
    "golf", "hotel", "india", "juliet", "kilo", "lima",
]
_WORDS_24_EXTRA = [
    "mike", "november", "oscar", "papa", "quebec", "romeo",
    "sierra", "tango", "uniform", "victor", "whiskey", "xray",
]
FAKE_MNEMONIC_12 = " ".join(_WORDS_12)
FAKE_MNEMONIC_24 = " ".join(_WORDS_12 + _WORDS_24_EXTRA)
CN_CHARS = chr(0x4E2D) + chr(0x6587)  # two Chinese characters
EMOJI = chr(0x1F40B)  # whale emoji


class SecretGuardTests(unittest.TestCase):
    def test_private_key_in_label_column_rejected(self):
        text = HEADER + "\n" + W1 + "," + FAKE_KEY + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "private_key")
        self.assertEqual(ctx.exception.line_no, 2)

    def test_private_key_with_0x_in_list_name_rejected(self):
        text = HEADER + "\n" + W1 + ",Whale," + FAKE_KEY_0X + ",\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "private_key")
        self.assertEqual(ctx.exception.line_no, 2)

    def test_private_key_error_message_has_no_secret_text(self):
        text = HEADER + "\n" + W1 + "," + FAKE_KEY + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        msg = str(ctx.exception)
        self.assertNotIn(FAKE_KEY, msg)
        self.assertNotIn("deadbeef", msg)
        self.assertIn("2", msg)
        self.assertIn("private_key", msg)

    def test_mnemonic_12_in_label_rejected(self):
        text = HEADER + "\n" + W1 + "," + FAKE_MNEMONIC_12 + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "mnemonic")
        self.assertEqual(ctx.exception.line_no, 2)

    def test_mnemonic_24_rejected(self):
        text = HEADER + "\n" + W1 + ",Whale,My List," + FAKE_MNEMONIC_24 + "\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "mnemonic")

    def test_mnemonic_error_message_has_no_words(self):
        text = HEADER + "\n" + W1 + "," + FAKE_MNEMONIC_12 + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        msg = str(ctx.exception)
        self.assertNotIn("foxtrot", msg)
        self.assertNotIn("juliet", msg)
        self.assertIn("mnemonic", msg)

    def test_mnemonic_split_by_commas_in_label_rejected(self):
        disguised = FAKE_MNEMONIC_12.replace(" ", ", ")
        text = HEADER + "\n" + W1 + "," + disguised + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "mnemonic")

    def test_secret_on_late_line_aborts_whole_import(self):
        rows = [HEADER, W1 + ",A,List,", W2 + ",B,List,", W3 + "," + FAKE_KEY + ",List,"]
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv("\n".join(rows))
        self.assertEqual(ctx.exception.line_no, 4)

    def test_clean_text_passes_scan(self):
        text = HEADER + "\n" + W1 + ",Whale One,My List,on\n"
        scan_text_for_secrets(text)  # must not raise
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)

    def test_short_word_label_not_flagged(self):
        text = HEADER + "\n" + W1 + ",big whale watching,My List,\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].label, "big whale watching")


class ParsingTests(unittest.TestCase):
    def test_standard_quoted_csv(self):
        text = (
            HEADER + "\n"
            + W1 + ',"Whale, The Big One",My List,on\n'
            + W2 + ",Small Fish,My List,\n"
        )
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.bad_rows, [])
        self.assertEqual(result.records[0].label, "Whale, The Big One")
        self.assertEqual(result.records[0].list_name, "My List")
        self.assertEqual(result.records[0].alerts, "on")
        self.assertEqual(result.records[1].wallet, W2)

    def test_unquoted_commas_label_restored_by_two_end_anchoring(self):
        # Label and list name both unquoted with commas: the split is
        # unknowable, so the middle fields stay merged, flagged
        # ambiguous, and the list name is not guessed.
        label = "Alpha Team, " + CN_CHARS + " " + EMOJI + ", Tier One"
        text = HEADER + "\n" + W1 + "," + label + ",Shared List,\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        rec = result.records[0]
        self.assertTrue(rec.label_list_ambiguous)
        self.assertEqual(rec.label_list_merged, label + ",Shared List")
        self.assertEqual(rec.label, label + ",Shared List")
        self.assertEqual(rec.list_name, "")
        self.assertEqual(rec.alerts, "")

    def test_unquoted_commas_roundtrip_multiple_rows(self):
        label_a = "One, Two, Three"
        label_b = "Four, Five"
        text = (
            HEADER + "\n"
            + W1 + "," + label_a + ",List A,x\n"
            + W2 + "," + label_b + ",List B,y\n"
        )
        result = import_cielo_csv(text)
        self.assertEqual(
            [r.label_list_merged for r in result.records],
            [label_a + ",List A", label_b + ",List B"],
        )
        self.assertTrue(all(r.label_list_ambiguous for r in result.records))
        self.assertEqual([r.list_name for r in result.records], ["", ""])
        self.assertEqual([r.alerts for r in result.records], ["x", "y"])

    def test_semicolon_delimiter(self):
        text = "Wallet;Label;List name;Alerts\n" + W1 + ";Whale;My List;on\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].label, "Whale")
        self.assertEqual(result.records[0].alerts, "on")

    def test_tab_delimiter(self):
        text = "Wallet\tLabel\tList name\tAlerts\n" + W1 + "\tWhale\tMy List\ton\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].list_name, "My List")

    def test_no_header(self):
        text = W1 + ",Whale,My List,on\n" + W2 + ",Fish,My List,\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.records[0].label, "Whale")

    def test_no_header_unquoted_commas(self):
        text = W1 + ",One, Two,My List,\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].label_list_merged, "One, Two,My List")
        self.assertTrue(result.records[0].label_list_ambiguous)
        self.assertEqual(result.records[0].list_name, "")

    def test_unclosed_quote_does_not_crash(self):
        text = HEADER + "\n" + W1 + ',"Whale One,My List,on\n'
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records) + len(result.bad_rows), 1)
        if result.records:
            self.assertNotIn('"', result.records[0].label)

    def test_bad_wallet_goes_to_bad_rows(self):
        text = (
            HEADER + "\n"
            + "not-an-address,Whale,My List,\n"
            + W1 + ",Good,My List,\n"
        )
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(len(result.bad_rows), 1)
        self.assertEqual(result.bad_rows[0].line_no, 2)
        self.assertEqual(result.bad_rows[0].reason, "invalid_wallet_address")
        self.assertNotIn("not-an-address", result.bad_rows[0].reason)

    def test_duplicate_wallet_goes_to_bad_rows(self):
        text = HEADER + "\n" + W1 + ",A,List,\n" + W1.upper().replace("0X", "0x") + ",B,List,\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(len(result.bad_rows), 1)
        self.assertEqual(result.bad_rows[0].reason, "duplicate_wallet")

    def test_nonascii_emoji_label_preserved_quoted(self):
        label = CN_CHARS + " " + EMOJI + " tracker"
        text = HEADER + "\n" + W1 + ',"' + label + '",My List,\n'
        result = import_cielo_csv(text)
        self.assertEqual(result.records[0].label, label)

    def test_short_row_padded(self):
        text = HEADER + "\n" + W1 + ",Only Label\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].label, "Only Label")
        self.assertEqual(result.records[0].list_name, "")

    def test_empty_and_blank_lines(self):
        self.assertEqual(import_cielo_csv("").records, [])
        text = HEADER + "\n\n" + W1 + ",A,List,\n\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.bad_rows, [])

    def test_header_case_insensitive(self):
        text = "wallet,label,list name,alerts\n" + W1 + ",A,List,on\n"
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].alerts, "on")

    def test_wallet_normalized_lowercase(self):
        mixed = "0xAaAaAaAaAaAaAaAaAaAaAaAaAaAaAaAaAaAaAaAa"
        text = HEADER + "\n" + mixed + ",A,List,\n"
        result = import_cielo_csv(text)
        self.assertEqual(result.records[0].wallet, mixed.lower())

    def test_to_dict_shape(self):
        text = HEADER + "\n" + W3 + ",A,List,on\n"
        rec = import_cielo_csv(text).records[0]
        self.assertEqual(
            rec.to_dict(),
            {"wallet": W3, "label": "A", "list_name": "List", "alerts": "on"},
        )


# ------------------------------------------------------------------
# Regression tests for the v2 rework items R1-R4. Every fixture is
# synthetic and obviously fake; the base58 and spaced-hex strings are
# repeating patterns, and the mnemonic-style phrases use
# phonetic-alphabet call signs, not wallet recovery words.
# ------------------------------------------------------------------

_B58_ALPHABET = (
    "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
)
FAKE_B58_KEY = (_B58_ALPHABET * 2)[:88]  # 88 chars, Solana-style fake
FAKE_HEX_SPACED = " ".join(["deadbeef"] * 8)  # 64 hex chars with spaces


class R1MergedAmbiguousTests(unittest.TestCase):
    def test_label_and_list_both_with_commas_merged_ambiguous(self):
        # Synthetic structure mirroring a real export shape: the label
        # and the list name each contain an unquoted comma.
        label_part = "Kraken Watch, Octopus " + EMOJI
        list_part = "Test Group, Sample " + EMOJI
        row = W1 + "," + label_part + "," + list_part + ",on"
        result = import_cielo_csv(HEADER + "\n" + row + "\n")
        self.assertEqual(len(result.records), 1)
        rec = result.records[0]
        self.assertTrue(getattr(rec, "label_list_ambiguous", False))
        merged = getattr(rec, "label_list_merged", "")
        self.assertIn("Kraken Watch", merged)
        self.assertIn("Test Group", merged)
        self.assertIn("Sample", merged)
        # The list name must not be silently guessed as a fragment.
        self.assertNotEqual(rec.list_name, "Sample " + EMOJI)
        self.assertEqual(rec.list_name, "")
        self.assertEqual(rec.alerts, "on")
        self.assertEqual(rec.wallet, W1)


class R2SecretGuardV2Tests(unittest.TestCase):
    def test_base58_key_in_label_rejected(self):
        text = HEADER + "\n" + W1 + "," + FAKE_B58_KEY + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "private_key")
        self.assertNotIn(FAKE_B58_KEY[:20], str(ctx.exception))

    def test_base58_key_in_wallet_column_aborts_whole_file(self):
        text = (
            HEADER + "\n"
            + W1 + ",Good,My List,\n"
            + FAKE_B58_KEY + ",Label,My List,\n"
        )
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "private_key")
        self.assertEqual(ctx.exception.line_no, 3)

    def test_mnemonic_title_case_rejected(self):
        phrase = " ".join(w.capitalize() for w in _WORDS_12)
        text = HEADER + "\n" + W1 + "," + phrase + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "mnemonic")

    def test_mnemonic_upper_case_rejected(self):
        phrase = " ".join(_WORDS_12).upper()
        text = HEADER + "\n" + W1 + "," + phrase + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "mnemonic")

    def test_mnemonic_numbered_rejected(self):
        phrase = " ".join(
            str(i + 1) + "." + w for i, w in enumerate(_WORDS_12)
        )
        text = HEADER + "\n" + W1 + "," + phrase + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "mnemonic")

    def test_hex_key_with_spaces_rejected(self):
        text = HEADER + "\n" + W1 + "," + FAKE_HEX_SPACED + ",My List,\n"
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertEqual(ctx.exception.kind, "private_key")

    def test_tx_hash_column_not_rejected(self):
        tx_hash = "0123456789abcdef" * 4  # 64 hex chars, synthetic hash
        text = (
            "Wallet,Label,List name,Alerts,TxHash\n"
            + W1 + ",Whale,My List,on," + tx_hash + "\n"
            + W2 + ",Fish,My List,," + tx_hash + "\n"
        )
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.bad_rows, [])
        self.assertEqual(result.records[0].label, "Whale")


class R3HeaderAliasTests(unittest.TestCase):
    def test_header_list_name_before_label_not_swapped(self):
        text = (
            "Wallet,List name,Label,Alerts\n"
            + W1 + ",My List,My Label,on\n"
        )
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].label, "My Label")
        self.assertEqual(result.records[0].list_name, "My List")
        self.assertEqual(result.records[0].alerts, "on")

    def test_header_label_in_first_column(self):
        text = (
            "Label,Wallet,List name,Alerts\n"
            + "My Label," + W1 + ",My List,on\n"
        )
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].wallet, W1)
        self.assertEqual(result.records[0].label, "My Label")
        self.assertEqual(result.records[0].list_name, "My List")

    def test_no_header_first_row_label_wallet_not_dropped(self):
        text = (
            W1 + ",Wallet,My List,on\n"
            + "not-an-address,X,My List,\n"
        )
        result = import_cielo_csv(text)
        # Bad-row identity: data rows == records + bad rows.
        self.assertEqual(len(result.records) + len(result.bad_rows), 2)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].label, "Wallet")
        self.assertEqual(len(result.bad_rows), 1)


class R4EncodingDelimiterTests(unittest.TestCase):
    def _load_bytes(self, data):
        with tempfile.NamedTemporaryFile(
            suffix=".csv", delete=False
        ) as fh:
            fh.write(data)
            path = fh.name
        return load_cielo_csv(path)

    def test_utf16_file_loads(self):
        text = HEADER + "\n" + W1 + ",Whale,My List,on\n"
        result = self._load_bytes(text.encode("utf-16"))
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].label, "Whale")

    def test_cp1252_file_loads(self):
        label = "Caf" + chr(0xE9)  # e-acute, cp1252 byte 0xe9
        text = HEADER + "\n" + W1 + "," + label + ",My List,on\n"
        result = self._load_bytes(text.encode("cp1252"))
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].label, label)

    def test_pipe_delimiter(self):
        text = (
            "Wallet|Label|List name|Alerts\n"
            + W1 + "|Whale|My List|on\n"
        )
        result = import_cielo_csv(text)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].list_name, "My List")
        self.assertEqual(result.records[0].alerts, "on")

    def test_garbage_file_single_line_error(self):
        data = bytes([0x81, 0x8D, 0x8F, 0x90, 0x9D, 0xFF, 0x81])
        with self.assertRaises(ValueError) as ctx:
            self._load_bytes(data)
        self.assertNotIsInstance(ctx.exception, UnicodeDecodeError)
        self.assertNotIn("\n", str(ctx.exception).strip())


class SecretGateColumnShiftTest(unittest.TestCase):
    """The tx-hash exemption must never cover a field that is returned."""

    TX_HEADER = "Wallet,Label,Tx hash,List name\n"

    def assert_rejected(self, text):
        with self.assertRaises(SecretDetectedError) as ctx:
            import_cielo_csv(text)
        self.assertNotIn(FAKE_KEY, str(ctx.exception))

    def test_unquoted_comma_does_not_hide_a_key(self):
        self.assert_rejected(self.TX_HEADER + W1 + ",a, " + FAKE_KEY + ",,L\n")

    def test_quoted_comma_does_not_hide_a_key(self):
        self.assert_rejected(self.TX_HEADER + W1 + ',"a,' + FAKE_KEY + '",,L\n')

    def test_no_exemption_without_a_usable_header(self):
        with self.assertRaises(ValueError):
            import_cielo_csv("Owner,Tx hash\n" + W1 + "," + FAKE_KEY + "\n")

    def test_normal_tx_hash_column_is_still_accepted(self):
        for label in ("a", '"a, b"'):
            result = import_cielo_csv(
                self.TX_HEADER + W1 + "," + label + "," + FAKE_KEY_0X + ",L\n")
            self.assertEqual(result.records[0].list_name, "L")
            self.assertNotIn(FAKE_KEY, str(result.records[0].to_dict()))

    def test_byte_array_key_is_rejected(self):
        numbers = [str(i) for i in range(3, 67)]
        for sep in (",", ", ", " "):
            for cell in (sep.join(numbers), '"[' + sep.join(numbers) + ']"'):
                self.assert_rejected(HEADER + "\n" + W1 + "," + cell + ",L,\n")
        ok = import_cielo_csv(HEADER + "\n" + W1 + ",1 2 3 2026 12 31,L,\n")
        self.assertEqual(ok.records[0].label, "1 2 3 2026 12 31")


class HeaderWalletColumnTest(unittest.TestCase):
    def test_wallet_aliases(self):
        for name in ("Public address", "Tracked wallet", "Wallet address"):
            result = import_cielo_csv(
                name + ",List name,Label\n" + W1 + ",MyList,MyLabel\n")
            self.assertEqual((result.records[0].label, result.records[0].list_name),
                             ("MyLabel", "MyList"))
            self.assertEqual(result.bad_rows, [])

    def test_unknown_wallet_header_is_refused_not_guessed(self):
        with self.assertRaises(ValueError) as ctx:
            import_cielo_csv("Owner,List name,Label\n" + W1 + ",MyList,MyLabel\n")
        self.assertNotIn("\n", str(ctx.exception))


if __name__ == "__main__":

    unittest.main()
