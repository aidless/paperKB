"""test_mock_injection.py — mock 注入必须完全绕开 sentence_transformers

回归背景（2026-12-05 五问审计）:
  load_resources() 曾在 `_model is None` 判断之前无条件
  `from sentence_transformers import SentenceTransformer`。于是即使
  tests/_mocks.py 已经注入 mock model，任何 search() 仍会强制 import
  torch/transformers（本机 ~19s，未安装时直接 ImportError）。
  本测试把 sentence_transformers 从 sys.modules 标记为不可导入，
  mock 路径必须照常工作。

运行:
  python -X utf8 -m unittest tests.test_mock_injection -v
"""
from __future__ import annotations
import os
import sys
import unittest

os.environ.setdefault('HF_HUB_OFFLINE', '1')
os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')

import kb_search
from tests._mocks import setup_mock_kb, teardown_mock_kb


class TestMockInjectionNeedsNoHeavyImport(unittest.TestCase):
    """mock KB 下 load_resources/search 不得依赖 sentence_transformers"""

    def setUp(self):
        self._blocked = ('sentence_transformers' in sys.modules)
        self._saved = sys.modules.get('sentence_transformers')
        # None in sys.modules 使 `import sentence_transformers` 抛 ImportError，
        # 模拟未安装 / 离线不可用的极端环境。
        sys.modules['sentence_transformers'] = None
        setup_mock_kb()

    def tearDown(self):
        teardown_mock_kb()
        if self._blocked:
            sys.modules['sentence_transformers'] = self._saved
        else:
            sys.modules.pop('sentence_transformers', None)

    def test_load_resources_keeps_injected_model(self):
        model, _index, ids, _conn = kb_search.load_resources()
        self.assertIs(model, kb_search._model)
        self.assertEqual(model.model_name, 'mock-model')
        self.assertTrue(ids)

    def test_search_works_without_sentence_transformers(self):
        results = kb_search.search('calibration', n=3, smart=False)
        self.assertTrue(results)
        self.assertLessEqual(len(results), 3)


if __name__ == '__main__':
    unittest.main(verbosity=2)
