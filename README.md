# LTX-AV ComfyUI Fix

ComfyUI main ブランチで新しい LTX-AV モデル（caption_channels=3840）を動作させるための暫定パッチです。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

## 問題

RuneXX さんの LTX-2.3 ワークフローは、Lightricks が実験的に公開した ComfyUI ブランチ
`feature/av_inference` で作成されています。

このブランチでは新しい LTX-AV モデルが Gemma 3 テキストエンコーダーの埋め込みベクトルを
映像 3840 次元・音声 3840 次元に分割します。

ところが通常の ComfyUI main は古い LTX-AV モデルを前提としており、
映像 4096 次元・音声 2048 次元での分割を想定しているため、テンソルのサイズ不一致で処理が止まります。

```
RuntimeError: split_with_sizes expects split_sizes to sum exactly to 7680
(input tensor's size at dimension 2), but got split_sizes=[4096, 2048]
```

---

## 解決方法

ComfyUI 本体の Python ファイル 3 箇所を修正します。

| ファイル | 修正内容 |
|----------|----------|
| `comfy/ldm/lightricks/av_model.py` | split サイズの動的計算フォールバック追加 |
| `comfy/ldm/lightricks/model.py` | `view()` → `reshape()` |
| `comfy/ldm/lightricks/av_model.py` | `view()` → `reshape()`（音声側） |

---

## Claude Code を使った自動修正（推奨）

`CLAUDE_CODE_SPEC_LTX_AV_FIX.md` を Claude Code に渡すだけで自動修正できます。

```bash
claude < CLAUDE_CODE_SPEC_LTX_AV_FIX.md
```

または Claude Code のチャットに MD ファイルの内容を貼り付けて実行してください。

---

## 手動修正

### Step 1：ComfyUI のパスを確認

**Windows:**
```powershell
Get-ChildItem -Path C:\,D:\ -Recurse -Filter "av_model.py" -ErrorAction SilentlyContinue 2>$null
```

**Linux/Mac:**
```bash
find / -name "av_model.py" -path "*/ldm/lightricks/*" 2>/dev/null
```

### Step 2：バックアップを作成

```bash
cp av_model.py av_model.py.bak
cp model.py model.py.bak
```

### Step 3：修正スクリプトを実行

**修正1（av_model.py - split サイズ不一致の解決）:**

```python
python -c "
file = r'YOUR_COMFYUI_PATH/comfy/ldm/lightricks/av_model.py'
with open(file, 'r', encoding='utf-8') as f:
    content = f.read()

old = '''        v_context_dim = self.caption_channels if self.caption_proj_before_connector is False else video_dim
        a_context_dim = self.caption_channels if self.caption_proj_before_connector is False else audio_dim
        v_context, a_context = torch.split(
            context, [v_context_dim, a_context_dim], len(context.shape) - 1
        )'''

new = '''        total_context_dim = context.shape[-1]
        v_context_dim = self.caption_channels if self.caption_proj_before_connector is False else video_dim
        a_context_dim = self.caption_channels if self.caption_proj_before_connector is False else audio_dim
        if v_context_dim + a_context_dim != total_context_dim:
            v_context_dim = total_context_dim // 2
            a_context_dim = total_context_dim - v_context_dim
        v_context, a_context = torch.split(
            context, [v_context_dim, a_context_dim], len(context.shape) - 1
        )'''

if old in content:
    content = content.replace(old, new)
    with open(file, 'w', encoding='utf-8') as f:
        f.write(content)
    print('SUCCESS')
else:
    print('SKIP: すでに修正済みか、バージョンが異なります')
"
```

**修正2（model.py - view → reshape）:**

```python
python -c "
file = r'YOUR_COMFYUI_PATH/comfy/ldm/lightricks/model.py'
with open(file, 'r', encoding='utf-8') as f:
    lines = f.readlines()
for i, line in enumerate(lines):
    if 'context = context.view(batch_size, -1, x.shape[-1])' in line:
        lines[i] = line.replace('.view(', '.reshape(')
        break
with open(file, 'w', encoding='utf-8') as f:
    f.writelines(lines)
print('SUCCESS')
"
```

**修正3（av_model.py - view → reshape 音声側）:**

```python
python -c "
file = r'YOUR_COMFYUI_PATH/comfy/ldm/lightricks/av_model.py'
with open(file, 'r', encoding='utf-8') as f:
    lines = f.readlines()
for i, line in enumerate(lines):
    if 'a_context = a_context.view(batch_size, -1, audio_dim)' in line:
        lines[i] = line.replace('.view(', '.reshape(')
        break
with open(file, 'w', encoding='utf-8') as f:
    f.writelines(lines)
print('SUCCESS')
"
```

---

## 注意事項

> ⚠️ `git pull` で ComfyUI を更新すると修正が上書きされます。更新後は再度修正が必要です。

- 修正1 は将来 ComfyUI が正式対応した際に不要になる可能性があります
- 修正2・3 は本質的な修正であり継続して有効です

---

## 動作確認環境

- ComfyUI v0.21.1
- PyTorch 2.8.0+cu128
- NVIDIA RTX 4060 Ti 16GB
- Windows 11

---

## 関連リンク

- [RuneXX LTX-2.3 Workflows](https://huggingface.co/RuneXX/LTX-2.3-Workflows)
- [RogoAI ComfyDoctor](https://github.com/RogoAI-Takeji/ComfyDoctor)
- [老後 AI チャンネル（YouTube）](https://www.youtube.com/@rogoai-takeji)

---

## ライセンス

MIT License

---

*RogoAI 老後 AI チャンネル — 高齢者にはやり直す時間がない*
