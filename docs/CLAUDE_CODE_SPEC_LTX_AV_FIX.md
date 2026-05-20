# LTX-AV ComfyUI 修正仕様書

## Claude Code 実行用

\---

## タスク概要

ComfyUI本体のPythonファイルを3箇所修正し、新しいLTX-AVモデル
（caption\_channels=3840）をComfyUI mainブランチで動作可能にする。

\---

## 事前確認

まず以下のコマンドでComfyUIのインストール場所を特定すること。

```bash
find / -name "av\_model.py" -path "\*/ldm/lightricks/\*" 2>/dev/null
```

Windowsの場合：

```powershell
Get-ChildItem -Path C:\\,D:\\ -Recurse -Filter "av\_model.py" -ErrorAction SilentlyContinue 2>$null
```

特定したパスを以下の`COMFYUI\_ROOT`に読み替えて作業すること。

\---

## 修正対象ファイル

```
COMFYUI\_ROOT/comfy/ldm/lightricks/av\_model.py  （2箇所）
COMFYUI\_ROOT/comfy/ldm/lightricks/model.py     （1箇所）
```

\---

## 修正1：av\_model.py - split\_sizes不一致の解決

### 問題

`\_prepare\_context`メソッド内で、contextテンソルを映像側・音声側に
分割する際、モデルのデフォルト値（4096+2048=6144）と
実際のテンソルサイズ（3840+3840=7680）が一致しないためエラーが発生する。

### 検索する文字列

```python
        v\_context\_dim = self.caption\_channels if self.caption\_proj\_before\_connector is False else video\_dim
        a\_context\_dim = self.caption\_channels if self.caption\_proj\_before\_connector is False else audio\_dim
        v\_context, a\_context = torch.split(
            context, \[v\_context\_dim, a\_context\_dim], len(context.shape) - 1
        )
```

### 置換後の文字列

```python
        total\_context\_dim = context.shape\[-1]
        v\_context\_dim = self.caption\_channels if self.caption\_proj\_before\_connector is False else video\_dim
        a\_context\_dim = self.caption\_channels if self.caption\_proj\_before\_connector is False else audio\_dim
        if v\_context\_dim + a\_context\_dim != total\_context\_dim:
            v\_context\_dim = total\_context\_dim // 2
            a\_context\_dim = total\_context\_dim - v\_context\_dim
        v\_context, a\_context = torch.split(
            context, \[v\_context\_dim, a\_context\_dim], len(context.shape) - 1
        )
```

### 修正の意図

実際のテンソルサイズから動的に分割比率を計算するフォールバックを追加する。
モデルのデフォルト値と実際のテンソルサイズが一致しない場合にのみ発動する。
すでに一致している場合は従来通り動作するため、他モデルへの影響はない。

\---

## 修正2：model.py - view → reshape

### 問題

`\_prepare\_context`メソッド内で、`torch.split()`後の非連続テンソルに
対して`view()`を使用しているためエラーが発生する。
`reshape()`は非連続テンソルにも対応している。

### 検索する文字列

```python
context = context.view(batch\_size, -1, x.shape\[-1])
```

### 置換後の文字列

```python
context = context.reshape(batch\_size, -1, x.shape\[-1])
```

### 修正の意図

`view()`を`reshape()`に変更するだけ。動作は同じで非連続テンソルにも対応する。

\---

## 修正3：av\_model.py - view → reshape（音声側）

### 問題

修正2と同じ理由。音声コンテキスト側でも同じ問題が発生する。

### 検索する文字列

```python
a\_context = a\_context.view(batch\_size, -1, audio\_dim)
```

### 置換後の文字列

```python
a\_context = a\_context.reshape(batch\_size, -1, audio\_dim)
```

\---

## 実行手順

1. 上記3箇所の修正を順番に実施する
2. 各修正後に「SUCCESS」または「SKIP（すでに修正済み）」を報告する
3. 3箇所すべての修正完了後にComfyUIの再起動を促す
4. 修正できない場合はエラー内容を報告する

\---

## 成功・失敗の判定

### 成功

* 検索文字列が見つかり、置換が完了した場合
* すでに修正済みの場合（SKIPとして報告）

### 失敗・要報告

* 検索文字列が見つからない場合
→ ComfyUIのバージョンが異なる可能性がある
→ 該当箇所のコードを表示して人間に判断を仰ぐ

\---

## 注意事項

* 修正前に必ずバックアップを作成すること

```bash
  cp av\_model.py av\_model.py.bak
  cp model.py model.py.bak
  ```

* `git pull`でComfyUIを更新すると修正が上書きされる
その場合は本仕様書に従い再度修正を実行すること
* 修正はComfyUI本体ファイルへの直接編集であり、
将来ComfyUIが正式対応した際には修正1は不要になる可能性がある
（修正2・3はより本質的な修正であり継続して有効）

\---

## 背景（Claude Codeへの補足情報）

* 対象モデル：LTX-AV（Lightricks製、音声+映像同時生成モデル）
* 問題の根本原因：ComfyUIの`model\_detection.py`が
新しいLTX-AVモデルの`caption\_proj\_before\_connector`パラメータを
検出できておらず、デフォルト値（4096+2048）のまま初期化される
* 本修正はその暫定パッチである
* 参照ワークフロー：RuneXX / LTX-2.3-Workflows（HuggingFace）
* 動作確認環境：ComfyUI v0.21.1、PyTorch 2.8.0+cu128、RTX 4060 Ti

\---

*RogoAI 老後AIチャンネル* 

