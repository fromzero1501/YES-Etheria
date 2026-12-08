import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ProjectStructureTest(unittest.TestCase):
    def test_expected_files_exist(self):
        expected = [
            "main.py",
            "main_debug.py",
            "pyproject.toml",
            "requirements.txt",
            "src/config.py",
            "src/tasks/EtheriaOneTimeTask.py",
            "src/tasks/BaseEtheriaTask.py",
            "src/tasks/etheria/DungeonTask.py",
            "src/tasks/etheria/EtheriaDailyBatchTask.py",
            "src/utils/template_vision.py",
            "src/scene/EtheriaScene.py",
            "src/interaction/EtheriaInteraction.py",
            "assets/coco_annotations.json",
        ]
        for relative_path in expected:
            with self.subTest(path=relative_path):
                self.assertTrue((ROOT / relative_path).exists())

    def test_python_files_parse(self):
        for path in (ROOT / "src").rglob("*.py"):
            with self.subTest(path=path.relative_to(ROOT)):
                ast.parse(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
