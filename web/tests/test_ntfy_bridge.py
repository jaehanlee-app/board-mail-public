# python3 -m unittest web/tests/test_ntfy_bridge.py
import importlib.util, pathlib, unittest
spec = importlib.util.spec_from_file_location('ntfy_bridge', pathlib.Path(__file__).resolve().parents[1] / 'tools' / 'ntfy_bridge.py')
nb = importlib.util.module_from_spec(spec); spec.loader.exec_module(nb)


class T(unittest.TestCase):
    def test_root_topic(self):
        self.assertEqual(nb.ntfy_root_topic('https://ntfy.sh/abc'), ('https://ntfy.sh/', 'abc'))
        self.assertEqual(nb.ntfy_root_topic('http://nas:8080/ntfy/abc/'), ('http://nas:8080/ntfy/', 'abc'))

    def test_message_has_no_body(self):
        l = {'id': '261105-1_role__coordinator_1', 'from': 'role:coordinator', 'to': ['user'], 'subject': '제목', 'impact': 'high',
             'body_md': 'SECRET-BODY'}
        m = nb.message_for(l, 'http://dev1:8787/web/')
        self.assertEqual(m['title'], '[high] 제목')
        self.assertEqual(m['message'], 'role:coordinator → user')
        self.assertEqual(m['priority'], 4)
        self.assertEqual(m['click'], 'http://dev1:8787/web/#/l/261105-1_role__coordinator_1')
        self.assertNotIn('SECRET-BODY', repr(m))

    def test_no_impact(self):
        m = nb.message_for({'id': 'x', 'from': 'a', 'to': [], 'subject': 's'}, '')
        self.assertEqual(m['title'], 's'); self.assertNotIn('click', m); self.assertEqual(m['priority'], 3)


if __name__ == '__main__':
    unittest.main()
