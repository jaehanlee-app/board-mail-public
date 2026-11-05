import unittest

from server import masking


class MaskingTest(unittest.TestCase):
    def check(self, text, n, must_not=()):
        out, c = masking.mask_text(text)
        self.assertEqual(c, n, out)
        for s in must_not:
            self.assertNotIn(s, out)
        return out

    def test_plain_text_untouched(self):
        t = "그냥 편지다. token 이라는 낱말과 secret 이야기, 비밀번호 바꾸기."
        self.assertEqual(self.check(t, 0), t)

    def test_known_patterns(self):
        fake = {
            "board": "bmt_" + "A1b2C3d4E5f6G7h8I9j0",
            "sk": "sk-ant-" + "abcdefghijklmnopqrstuv",
            "gh": "ghp_" + "a" * 36,
            "aws": "AKIA" + "ABCDEFGHIJKLMNOP",
            "slack": "xoxb-" + "1234567890-abcdef",
        }
        for name, secret in fake.items():
            with self.subTest(name):
                out = self.check("앞 %s 뒤" % secret, 1, must_not=[secret])
                self.assertIn(masking.MASK, out)
                self.assertTrue(out.startswith("앞 ") and out.endswith(" 뒤"))

    def test_key_value_keeps_key(self):
        out = self.check("API_KEY=" + "q" * 20 + "\npassword: hunter2hunter2", 2)
        self.assertIn("API_KEY=" + masking.MASK, out)
        self.assertIn("password: " + masking.MASK, out)

    def test_bearer_and_url(self):
        out = self.check("Authorization: Bearer " + "x" * 30, 1)
        self.assertIn("Bearer " + masking.MASK, out)
        out = self.check("https://user:" + "p" * 10 + "@example.com/x", 1)
        self.assertIn("https://user:" + masking.MASK + "@example.com", out)

    def test_pem_block(self):
        pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----"
        out = self.check("키:\n" + pem + "\n끝", 1, must_not=["MIIabc"])
        self.assertTrue(out.endswith("끝"))

    def test_idempotent(self):
        once, n = masking.mask_text("token=" + "z" * 20)
        twice, m = masking.mask_text(once)
        self.assertEqual((n, m), (1, 0))
        self.assertEqual(once, twice)

    def test_mask_value_recursive(self):
        v, n = masking.mask_value({"a": ["ghp_" + "b" * 36, 3], "b": {"c": "secret=" + "s" * 12}})
        self.assertEqual(n, 2)
        self.assertEqual(v["a"][1], 3)


if __name__ == "__main__":
    unittest.main()
