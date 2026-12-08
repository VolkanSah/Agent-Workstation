"""Static safety check: the new listener is guarded even if called by fn_index."""
import ast
import unittest
from pathlib import Path

class GuardContract(unittest.TestCase):
    def test_guard_and_public_defaults(self):
        source=Path(__file__).resolve().parents[1].joinpath('app.py').read_text()
        tree=ast.parse(source)
        matches=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='ui_hub_owner_monitor']
        self.assertEqual(len(matches),1)
        self.assertTrue(any(isinstance(d,ast.Call) and isinstance(d.func,ast.Name) and d.func.id=='guarded'
                            and d.args and isinstance(d.args[0],ast.Constant) and d.args[0].value=='owner'
                            for d in matches[0].decorator_list))
        self.assertIn('hub_monitor_result = gr.JSON(value={})',source)
