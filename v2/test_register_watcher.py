import unittest
from unittest.mock import Mock
import config_manager as cm
import register_watcher as reg


class RegistrationTests(unittest.TestCase):
    def test_destination(self):
        self.assertEqual(reg.destination("http://10.10.30.3:8080"), ("10.10.30.3", 8080))
        for url in ("https://10.1.1.1", "http://localhost", "http://127.0.0.1",
                    "http://8.8.8.8", "http://10.1.1.1/path", "http://u:p@10.1.1.1", "http://10.1.1.1?q=1"):
            with self.subTest(url=url), self.assertRaises(cm.ConfigError):
                reg.destination(url)

    def test_post_binds_node_ip_and_does_not_follow_redirect(self):
        factory=Mock()
        conn=factory.return_value
        response=conn.getresponse.return_value
        response.status=200
        response.read.return_value=b'{"ok":true,"node":"myEnv","registered":true,"changed":true}'
        self.assertTrue(reg.register("http://10.10.30.3:8080","192.168.20.21","myEnv",factory)["registered"])
        factory.assert_called_once_with("10.10.30.3",8080,timeout=8,source_address=("192.168.20.21",0))
        self.assertEqual(conn.request.call_args.args[:2],("POST","/api/v1/nodes/register"))
        conn.close.assert_called_once()
        response.status=302
        with self.assertRaises(cm.ConfigError):
            reg.register("http://10.10.30.3:8080","192.168.20.21","myEnv",factory)
