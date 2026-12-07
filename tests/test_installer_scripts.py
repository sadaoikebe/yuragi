"""DESIGN「インストール・更新・アンインストール」: what can be checked of the installer scripts without Windows.

The elevated part gets exactly the arguments setup/uninstall meant, however
odd the paths (spaces, quotes, Japanese; its own path too): the
-EncodedCommand round trip.

PowerShell runs it: the one YURAGI_PWSH names, else pwsh, else Windows
PowerShell 5.1 (powershell, what users run).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PWSH = os.environ.get("YURAGI_PWSH") or shutil.which("pwsh") or shutil.which("powershell")
UTF8_OUTPUT = "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false;"


def pwsh(script: str) -> str:
    """The script's output. As UTF-8: the console's code page differs from machine to machine."""
    result = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", UTF8_OUTPUT + script],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return result.stdout


def ps_quote(text: str) -> str:
    """A PowerShell single-quoted string (it reads U+2018, U+2019, U+201A and U+201B as ' too)."""
    return "'" + "".join(c * 2 if c in "'\u2018\u2019\u201a\u201b" else c for c in text) + "'"


def function_text(path: Path, name: str) -> str:
    """One function's definition, taken from the script by PowerShell's own parser."""
    out = pwsh(
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{path}', [ref]$null, [ref]$null);"
        f"$ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst]"
        f" -and $n.Name -eq '{name}' }}, $true)[0].Extent.Text")
    if not out.strip():
        raise AssertionError(f"{name} not found in {path}")
    return out


@unittest.skipIf(PWSH is None, "neither pwsh nor powershell is installed (set YURAGI_PWSH)")
class PowerShellTest(unittest.TestCase):
    def test_elevated_arguments_survive_encoding(self):
        odd = {
            "Tag": "v0.2.0",
            # PowerShell reads U+2019 (and U+2018, U+201A, U+201B) as a single quote too.
            "DllSource": r"C:\Users\O’Brien; Write-Output INJECTED #\テスト user\versions\v0.2.0\download\yuragi_tip.dll",
            "BrokerSource": r"C:\Users\O'Brien\AppData\Local\yuragi-ime\versions\v0.2.0\download\yuragi-broker.exe",
            "ResultFile": "",
        }
        with tempfile.TemporaryDirectory() as tmp:
            result = Path(tmp) / "result dir" / "r.json"
            result.parent.mkdir()
            odd["ResultFile"] = str(result)
            fake = Path(tmp) / "O'Brien ’s の script" / "elevated.ps1"
            fake.parent.mkdir()
            fake.write_text("param([string]$Action, [string]$ResultFile, [string]$Tag, "
                            "[string]$DllSource, [string]$BrokerSource)\n"
                            "[IO.File]::WriteAllText($ResultFile, ($PSBoundParameters | ConvertTo-Json))",
                            encoding="utf-8-sig")
            def run(encoded):
                return subprocess.run([PWSH, "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
                                      capture_output=True, encoding="utf-8", errors="replace", timeout=120)

            args = ["-Action", "install"]
            for key, value in odd.items():
                args += [f"-{key}", value]
            listed = ", ".join(ps_quote(a) for a in args)
            for script in ("setup.ps1", "uninstall.ps1"):
                with self.subTest(script=script):
                    func = function_text(ROOT / "packaging" / script, "New-ElevatedCommand")
                    encoded = pwsh(f"{func}\nNew-ElevatedCommand {ps_quote(str(fake))} @({listed})").strip()
                    done = run(encoded)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    got = json.loads(result.read_text(encoding="utf-8-sig"))
                    self.assertEqual(got, {"Action": "install", **odd})
                    result.unlink()


if __name__ == "__main__":
    unittest.main()
