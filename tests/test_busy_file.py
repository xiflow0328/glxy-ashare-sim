# -*- coding: utf-8 -*-
"""Windows：文件正被别的进程开着的那一瞬，打开和替换都会被拒。要等一等再来，不能报「账本坏了」，也不能把这一笔丢了。"""
import builtins
import os
import shutil
import tempfile
import unittest
from unittest import mock

from ashare_sim import config, store


class TestBusyFile(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="ashare-sim-test-")
        self.addCleanup(shutil.rmtree, self.home, True)
        config.configure(home=self.home)
        store.save_json("accounts.json", {"a": 1})
        self.left = 0

    def refuse(self, real):
        def act(*a, **k):
            if self.left and any(str(x).endswith("accounts.json") for x in a[:2]):
                self.left -= 1
                raise PermissionError(13, "Permission denied")
            return real(*a, **k)
        return act

    def busy(self, times, waits=True, secs=3.0):
        self.left = times
        ps = [mock.patch.object(config, "BUSY_WAITS", waits), mock.patch.object(config, "BUSY_SECS", secs),
              mock.patch.object(builtins, "open", self.refuse(builtins.open)),
              mock.patch.object(os, "replace", self.refuse(os.replace))]
        for x in ps:
            x.start()
            self.addCleanup(x.stop)

    def test_ledger_read_waits_instead_of_calling_it_corrupt(self):
        self.busy(3)
        self.assertEqual(store.load_ledger("accounts.json", {}), {"a": 1})
        self.assertEqual([x for x in os.listdir(self.home) if "corrupt" in x], [])

    def test_cache_read_waits_instead_of_pretending_it_is_empty(self):
        self.busy(3)
        self.assertEqual(store.load_json("accounts.json", {}), {"a": 1})

    def test_save_waits_and_lands(self):
        real = os.replace
        self.busy(3)
        store.save_json("accounts.json", {"a": 2})
        self.assertEqual(self.left, 0)
        self.assertIsNot(os.replace, real)
        self.assertEqual(store.load_ledger("accounts.json", {}), {"a": 2})

    def test_gives_up_after_a_while(self):
        self.busy(10 ** 6, secs=0.05)
        with self.assertRaises(store.CorruptFile):
            store.load_ledger("accounts.json", {})

    def test_elsewhere_it_is_a_real_refusal(self):
        self.busy(1, waits=False)
        with self.assertRaises(PermissionError):
            store.save_json("accounts.json", {"a": 3})


if __name__ == "__main__":
    unittest.main()
