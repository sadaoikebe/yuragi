# Third-party notices

Original code in this repository is under the MIT License (`LICENSE`).
The data and software that the installer fetches (the dictionary, the Python
runtime and its packages, the language model) are under their own terms.
Those terms do **not** relicense the IME source. They apply to the named
items only. None of them is stored in this repository, and all but one
are not attached to a release: `setup.ps1` downloads each one on the
user's PC from the source named below. The one exception is the settings
window's runtime ("Settings window runtime" below), which the release
attaches inside `yuragi-settings.zip`.

One thing that is stored in this repository (and so is in the release's
source zip) is also not MIT: Mozc's symbol data (`data/symbol.tsv`, under
Mozc's BSD-3-Clause license; "Mozc symbol data" below).

The kana layout and the rules for telling simultaneous key presses from
sequential ones follow the NICOLA layout specification published by the
Japanese input consortium: NICOLA 配列規格書（日本語入力コンソーシアム）
http://nicola.sunicom.co.jp/spec/kikaku.htm

The test fixture `tests/fixtures/stage1_synthetic.jsonl` was written for this
project (MIT).

## Mozc open-source dictionary

Location: `%LOCALAPPDATA%\yuragi-ime\shared\dict\<id>\` when installed;
`third_party/mozc_oss_dict/` in a development checkout.

All files (`dictionary*.txt`, `connection_single_column.txt`, `suffix.txt`,
`id.def`, `evaluation.tsv`, `README.txt`, `README.md`) are fetched from
`src/data/dictionary_oss/` at the upstream commit pinned in
`yuragi/lattice/mozc_dict.py` by `python -m tools.eval.fetch_mozc_dict`.
None of these files is
stored in git. Runtime conversion uses this dictionary.

Upstream: https://github.com/google/mozc  
The Mozc project itself is BSD-3-Clause (Google Inc.). Dictionary sources
inside Mozc additionally include IPAdic (NAIST / ICOT) and the Okinawa
dictionary (public domain). The IPAdic / ICOT and Okinawa terms are in the
fetched `README.txt` (kept next to the dictionary). The Google
BSD-3-Clause text is Mozc's own license, not part of the fetched files.
All of them are reproduced below as required.

### Mozc symbol data

Location: `data/symbol.tsv` (in the release's source zip and the installed
application).

`src/data/symbol/symbol.tsv` of Mozc at the same upstream commit as the
dictionary (pinned in `yuragi/lattice/mozc_dict.py`), stored in git
without changes.
Conversion uses it to offer symbols for their readings (きごう, やじるし).
It is not part of `src/data/dictionary*`, so the IPAdic / ICOT and Okinawa
terms do not apply to it: only Mozc's BSD-3-Clause license below
(Copyright 2010-2018, Google Inc.) does.

### Google / Mozc (BSD-3-Clause)

Copyright 2010-2018, Google Inc.  
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

* Redistributions of source code must retain the above copyright
  notice, this list of conditions and the following disclaimer.
* Redistributions in binary form must reproduce the above
  copyright notice, this list of conditions and the following disclaimer
  in the documentation and/or other materials provided with the
  distribution.
* Neither the name of Google Inc. nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

### IPAdic (NAIST) and ICOT Free Software

Applies to Mozc `src/data/dictionary*` (including the files this project
fetches or copies from that tree).

Copyright 2000, 2001, 2002, 2003 Nara Institute of Science
and Technology.  All Rights Reserved.

Use, reproduction, and distribution of this software is permitted.
Any copy of this software, whether in its original form or modified,
must include both the above copyright notice and the following
paragraphs.

Nara Institute of Science and Technology (NAIST),
the copyright holders, disclaims all warranties with regard to this
software, including all implied warranties of merchantability and
fitness, in no event shall NAIST be liable for
any special, indirect or consequential damages or any damages
whatsoever resulting from loss of use, data or profits, whether in an
action of contract, negligence or other tortuous action, arising out
of or in connection with the use or performance of this software.

A large portion of the dictionary entries
originate from ICOT Free Software.  The following conditions for ICOT
Free Software applies to the current dictionary as well.

Each User may also freely distribute the Program, whether in its
original form or modified, to any third party or parties, PROVIDED
that the provisions of Section 3 ("NO WARRANTY") will ALWAYS appear
on, or be attached to, the Program, which is distributed substantially
in the same form as set out herein and that such intended
distribution, if actually made, will neither violate or otherwise
contravene any of the laws and regulations of the countries having
jurisdiction over the User or the intended distribution itself.

NO WARRANTY

The program was produced on an experimental basis in the course of the
research and development conducted during the project and is provided
to users as so produced on an experimental basis.  Accordingly, the
program is provided without any warranty whatsoever, whether express,
implied, statutory or otherwise.  The term "warranty" used herein
includes, but is not limited to, any warranty of the quality,
performance, merchantability and fitness for a particular purpose of
the program and the nonexistence of any infringement or violation of
any right of any third party.

Each user of the program will agree and understand, and be deemed to
have agreed and understood, that there is no warranty whatsoever for
the program and, accordingly, the entire risk arising from or
otherwise connected with the program is assumed by the user.

Therefore, neither ICOT, the copyright holder, or any other
organization that participated in or was otherwise related to the
development of the program and their respective officials, directors,
officers and other employees shall be held liable for any and all
damages, including, without limitation, general, special, incidental
and consequential damages, arising out of or otherwise in connection
with the use or inability to use the program or any product, material
or result produced or otherwise obtained by using the program,
regardless of whether they have been advised of, or otherwise had
knowledge of, the possibility of such damages at any time during the
project or thereafter.  Each user will be deemed to have agreed to the
foregoing by his or her commencement of use of the program.  The term
"use" as used herein includes, but is not limited to, the use,
modification, copying and distribution of the program and the
production of secondary products from the program.

In the case where the program, whether in its original form or
modified, was distributed or delivered to or received by a user from
any person, organization or entity other than ICOT, unless it makes or
grants independently of ICOT any specific warranty to the user in
writing, such person, organization or entity, will also be exempted
from and not be held liable to the user for any such damages as noted
above as far as the program is concerned.

### Okinawa dictionary

Public Domain Dataです。使用・変更・配布に関しては一切の制限をつけません。
商品などに組み込むことも自由に行なってください。すでにいくつかの辞書には沖縄辞書が採用されています。
勝手ながら、沖縄辞書に寄贈された辞書も in the Public Domain' 扱いとさせていただきます。

## Python runtime and packages (fetched at install time)

Location when installed: `%LOCALAPPDATA%\yuragi-ime\shared\runtime\<id>\`.
`setup.ps1` builds this runtime on the user's PC from the official sources
below. Each package keeps the license files its own wheel carries, in
`Lib\site-packages\<name>-<version>.dist-info\`.

| Component | Version | License | Source |
| --- | --- | --- | --- |
| Python (Windows embeddable package) | 3.13.7 | PSF License Agreement (Python Software Foundation License Version 2), together with the licenses of the components Python bundles | https://www.python.org/ftp/python/3.13.7/ |
| pip (runs the installation of the packages; not kept in the runtime) | 26.3 | MIT | PyPI |
| PyTorch (`torch`, CPU build, or on a PC with a CUDA-capable NVIDIA GPU the CUDA 12.8 / 12.6 build) | 2.9.1 | BSD-3-Clause; the third-party components it bundles are listed with their licenses in its `LICENSE` and `NOTICE`. The CUDA builds also bundle NVIDIA CUDA runtime libraries (cuBLAS, cuDNN and others), redistributed by PyTorch under NVIDIA's license terms for them | https://download.pytorch.org/whl/cpu, https://download.pytorch.org/whl/cu128, https://download.pytorch.org/whl/cu126 |
| transformers | 4.57.1 | Apache-2.0 | PyPI |

The Python embeddable package carries its own `LICENSE.txt` (the PSF
License Agreement and the licenses of the software incorporated into
Python); it stays at the top of the runtime folder.

### Settings window runtime (attached to the release)

The settings window on Windows (`src/settings`) is published with what it
runs on beside its exe, and the release workflow attaches that folder as
`yuragi-settings.zip`. The files come, unmodified, from these NuGet packages
(restored on the build runner):

| Files | Component | License |
| --- | --- | --- |
| `Microsoft.UI.Xaml*`, `Microsoft.WindowsAppRuntime*` and the other Windows App SDK files | Windows App SDK 2.7.0 (WinUI 3) | Microsoft Software License Terms, Microsoft Windows App SDK (`license.txt` in the package `Microsoft.WindowsAppSDK.WinUI`); section 3 permits distributing the files the package places with an application |
| `coreclr.dll`, `System.*.dll` and the other .NET files | .NET 10 runtime | MIT (`LICENSE.TXT` and `THIRD-PARTY-NOTICES.TXT` in the package `Microsoft.NETCore.App.Runtime.win-x64`) |
| `Microsoft.Web.WebView2.Core.dll`, `Microsoft.Web.WebView2.Core.Projection.dll`, `WebView2Loader.dll` | Microsoft Edge WebView2 SDK 1.0.3719.77 (placed by the Windows App SDK package) | BSD-style, below (`LICENSE.txt` in the package `Microsoft.Web.WebView2`) |

The Windows App SDK files are not under this project's MIT license: whoever
installs or passes on `yuragi-settings.zip` does so under the Microsoft
Software License Terms named above. The installer says so before it downloads.

The WebView2 SDK's license:

```
Copyright (C) Microsoft Corporation. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

   * Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.
   * Redistributions in binary form must reproduce the above
copyright notice, this list of conditions and the following disclaimer
in the documentation and/or other materials provided with the
distribution.
   * The name of Microsoft Corporation, or the names of its contributors
may not be used to endorse or promote products derived from this
software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

On macOS the runtime is a relocatable CPython 3.13.18 build from
https://github.com/astral-sh/python-build-standalone (release 20261124; the PSF
License Agreement and the licenses of the components it bundles, in the runtime's
`lib/python3.13/LICENSE.txt`), pinned by SHA-256 in `packaging/mac/setup.sh`. Its
packages are pinned in `packaging/mac/requirements.txt`.

The packages above and their dependencies are pinned, each with its version
and SHA-256 in `packaging/requirements.txt`. These are the dependencies, with
the licenses their wheels declare:

| Package | License declared by the wheel |
| --- | --- |
| huggingface_hub, tokenizers, safetensors, requests | Apache-2.0 |
| regex | Apache-2.0 AND CNRI-Python |
| packaging | Apache-2.0 OR BSD-2-Clause |
| numpy | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0; its license file also lists the libraries the Windows wheel bundles (OpenBLAS and LAPACK, BSD-style; the GCC runtime library, GPL-3.0-or-later WITH GCC-exception-3.1) |
| fsspec, idna, markupsafe, networkx | BSD-3-Clause |
| colorama, jinja2, mpmath, sympy | BSD |
| certifi | MPL-2.0 |
| tqdm | MPL-2.0 AND MIT |
| filelock, urllib3, charset-normalizer, PyYAML, setuptools | MIT |
| typing_extensions | PSF-2.0 |

The `tokenizers` wheel carries no license file.

## Language model zenz-v2.5 (fetched at install time)

Location when installed: `%LOCALAPPDATA%\yuragi-ime\shared\model\<revision>\`.

The installer always fetches the small model (used on the CPU), and the
medium model too when it installs the GPU build of PyTorch.

| | |
| --- | --- |
| Model | `Miwa-Keita/zenz-v2.5-medium` by Keita Miwa |
| Revision | `623bc8edf5417129b8269b628223d08245e9c68e` (pinned in `packaging/fetch_model.py`) |
| License | Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0), https://creativecommons.org/licenses/by-sa/4.0/ (`license: cc-by-sa-4.0` in the model card) |
| Source | https://huggingface.co/Miwa-Keita/zenz-v2.5-medium |
| Base model | `ku-nlp/gpt2-medium-japanese-char` (Kyoto University, CC BY-SA 4.0), https://huggingface.co/ku-nlp/gpt2-medium-japanese-char, as stated in the model card |

| | |
| --- | --- |
| Model | `Miwa-Keita/zenz-v2.5-small` by Keita Miwa |
| Revision | `1e408d69a7e284efa4e4d63e456f50e363a82953` (pinned in `packaging/fetch_model.py`) |
| License | Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0), https://creativecommons.org/licenses/by-sa/4.0/ (`license: cc-by-sa-4.0` in the model card) |
| Source | https://huggingface.co/Miwa-Keita/zenz-v2.5-small |
| Base model | `ku-nlp/gpt2-small-japanese-char` (Kyoto University, CC BY-SA 4.0), https://huggingface.co/ku-nlp/gpt2-small-japanese-char, as stated in the model card |

The installer downloads each repository unmodified at that revision, so the
model card (`README.md`, with its license statement) is kept next to the
model files. yuragi does not modify, convert or redistribute the model; it
only runs it to convert text. The model is provided by its
author "as is", without warranties (CC BY-SA 4.0, Section 5). The license
covers the model files only; it does not apply to the IME source (MIT) or
to text converted with it.

## Product icon (hand-drawn)

Location: `assets/icon/`

The product icon is a hand-drawn hiragana 「あ」. A pencil drawing was taken
from a photo and traced into an outline (`assets/icon/src/glyph.json`); the
`.svg` / `.ico` files are made from that outline and are also compiled into
`yuragi_tip.dll` and `yuragi-broker.exe`. No font outline is used.

## Other references (not copied)

| 何 | 扱い |
| --- | --- |
| SampleIME (Windows-classic-samples) | MIT。TSF の読み物。ソースは同梱していない |
| CorvusSKK | MIT ほか。TSF の読み物。ソースは同梱していない |
| Mozc win32 tip | BSD-3-Clause。作法の参照。ソースは同梱していない |
| Mozc の macOS 版（`src/mac/main.mm`） https://github.com/google/mozc | BSD-3-Clause。macOS 版で入力ソースを登録する手順（`src/mac/Register.swift`）の参照。ソースは同梱していない |
| Zenzai（AzooKeyKanaKanjiConverter） https://github.com/azooKey/AzooKeyKanaKanjiConverter | MIT。zenz に表記を書かせる手順とプロンプトの書式（`yuragi/ime/zenz.py`、`docs/CONVERSION.md`）の参照。ソースは同梱していない |
| axwatch https://github.com/AprilNEA/axwatch | Apache-2.0 または MIT。macOS の許可が変わったときに OS が出す知らせについての測定結果の参照。ソースは同梱していない |
| NICOLA 配列規格書（日本語入力コンソーシアム） http://nicola.sunicom.co.jp/spec/kikaku.htm | かな配列と同時打鍵の判定規則はこの規格に基づく |
| 「Ｊａｐａｎｉｓｔのキー割り当て（デフォルト設定）～親指シフト・キーボード（FMV－KB２３２、FKB７６２８）指定時～」（shibue、ブログ「東京の空の下より」、2011年） http://dohenkutsu.cocolog-nifty.com/japanist_key_assign.pdf | Japanist プリセット（`yuragi/data/keymaps/japanist.json`）の、キーの働きの参照 |

`data/nicola_a.json` is a hiragana face table written from the kana
assignment in that specification. `data/nicola_j.json` is the same for the
JIS keyboard, following the specification and the NICOLA JIS draft cited in
`docs/JIS-LAYOUT.md`.

Japanist is a product of Fujitsu. The Japanist preset is written by hand from
the facts in the references above (which key does what); it contains no
Japanist code, data or text, and yuragi is not affiliated with Fujitsu.
