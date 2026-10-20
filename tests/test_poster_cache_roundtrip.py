import json
import os
import tempfile
import unittest
from unittest.mock import patch

import app.app as app_module


class PosterCacheRoundTripTestCase(unittest.TestCase):
    """磁盘缓存 key 序列化/反序列化：aliases(tuple) 经 JSON 会变 list，
    加载时必须转回 tuple，否则与运行时查询键永不相等、磁盘缓存全失效。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.cache_file = os.path.join(self.tmpdir.name, 'drama_poster_cache.json')

    def _write_disk(self, key):
        entry = {'ts': app_module.time.time(), 'ttl': 24 * 3600,
                 'value': {'poster': 'https://x/p.jpg'}}
        payload = {'version': 1, 'entries': {app_module._poster_cache_key_str(key): entry}}
        with open(self.cache_file, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False)

    def test_load_restores_tuple_aliases(self):
        # 含 tuple 别名的海报键
        key = ('poster', 'digest', 'zh-CN', '测试剧', 'tv', 123, '2026', ('别名1', '别名2'))
        self._write_disk(key)
        app_module._DRAMA_SUBSCRIPTIONS_CACHE.clear()
        with patch.object(app_module, '_DRAMA_POSTER_CACHE_FILE', self.cache_file), \
             patch.object(app_module, '_DRAMA_POSTER_CACHE_LOADED', False):
            app_module._load_drama_poster_disk_cache()
        loaded_keys = [k for k in app_module._DRAMA_SUBSCRIPTIONS_CACHE if isinstance(k, tuple) and k and k[0] == 'poster']
        self.assertEqual(loaded_keys, [key])  # 必须与原始 tuple 键完全相等

    def test_load_restores_empty_aliases(self):
        key = ('poster', 'digest', 'zh-CN', '测试剧', 'tv', 123, '2026', ())
        self._write_disk(key)
        app_module._DRAMA_SUBSCRIPTIONS_CACHE.clear()
        with patch.object(app_module, '_DRAMA_POSTER_CACHE_FILE', self.cache_file), \
             patch.object(app_module, '_DRAMA_POSTER_CACHE_LOADED', False):
            app_module._load_drama_poster_disk_cache()
        loaded_keys = [k for k in app_module._DRAMA_SUBSCRIPTIONS_CACHE if isinstance(k, tuple) and k and k[0] == 'poster']
        self.assertEqual(loaded_keys, [key])


if __name__ == '__main__':
    unittest.main()
