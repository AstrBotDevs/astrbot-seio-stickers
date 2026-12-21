<p align="center">
  <img src="assets/readme-header.webp" alt="AstrBot seio娘表情包" width="128" height="128">
</p>

<h1 align="center"><b>AstrBot seio娘表情包</b></h1>

<p align="center">
  共 290 个 seio娘动态表情
  <br>
  素材画师 @失效药片 · 制作软件 <a href="https://emotelab.app/">@emotelab</a>
  <br>
  仅限非商业使用；可自由下载、分享与分发
</p>

---

## 预览

<p align="center">
  <img src="assets/sticker-preview.webp" alt="表情包预览">
</p>

## 下载

请在 GitHub Release 页面下载需要的 ZIP：

| ZIP | 档位 |
| --- | --- |
| `astrbot-seio-stickers-gif.zip` | 原始 GIF，画质和帧率优先 |
| `astrbot-seio-stickers-gif-optimized.zip` | 原尺寸压缩 GIF，保留逐帧时长和透明度，RGB 各通道误差最多 1 级 |
| `astrbot-seio-stickers-gif-240-500k.zip` | 240×240 GIF，单个文件不超过 500,000 字节，保留全部帧，适合 QQ / 微信 |
| `astrbot-seio-stickers-webm.zip` | WebM，适合网页或需要更小体积的场景 |
| `astrbot-seio-stickers-webp.zip` | WebP，适合支持 WebP 的平台 |
| `astrbot-seio-stickers-telegram-webm.zip` | Telegram WebM，512x512、30 FPS、3 秒以内、单个文件 256KiB 以内 |

不知道下哪个的话，优先下载 `astrbot-seio-stickers-gif.zip`。

两个压缩 GIF 档都保留原图的帧数、逐帧时长和循环设置。原尺寸档只合并非常接近的颜色。500KB 档使用整段动画共享的调色板。少数长动画会缩小画面并居中补透明边，ZIP 内 `manifest.json` 的 `content_size` 记录缩放区域的边长。

<details>
<summary>本地构建和检查压缩 GIF</summary>

需要 Python 3.12 和 gifsicle。在虚拟环境中运行以下命令。

```sh
python3 -m pip install -r scripts/requirements.txt
python3 -m unittest discover -s scripts -p 'test_*.py'
python3 scripts/build_release_assets.py --target gif-optimized --target gif-240-500k --jobs 2
python3 scripts/verify_release_assets.py --deep --require-all-gifs
```

深度检查会从 ZIP 解码每一帧，与 `stickers/` 中的原图比对。500KB 档以同尺寸缩放后的原帧为基准，透明轮廓按 alpha ≥ 128 判定。每帧可见像素的 RGB 平均绝对误差上限为 8（满量程 255）。若无法兼顾体积、帧数和色差，构建会报出文件名并停止。

涉及素材、清单或构建脚本的 PR 和正式发布都会检查两个压缩包是否完整，并执行逐帧比对。本地抽样可在构建时加 `--limit 2`，验证时省略 `--require-all-gifs`。

</details>

## 说明

本仓库只是表情包资源，不包含 AstrBot 插件代码。
