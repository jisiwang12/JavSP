![JavSP](https://github.com/Yuukiy/JavSP/blob/master/image/javsp_logo.png?raw=true)

# Jav Scraper Package

**汇总多站点数据的AV元数据刮削器**

提取影片文件名中的番号信息，自动抓取并汇总多个站点数据的 AV 元数据，按照指定的规则分类整理影片文件，并创建供 Emby、Jellyfin、Kodi 等软件使用的元数据文件

**Docker & WebUI**: 由于精力所限，目前还没有做Docker的支持。此外，UI界面也不是[此项目的目标](https://github.com/Yuukiy/JavSP/issues/148)。如果你需要这两个功能，可以试试[@tetato/JavSP-Docker](https://github.com/tetato/JavSP-Docker)

**i18n**: This project currently supports only Chinese. However, if you're willing, you can [vote here](https://github.com/Yuukiy/JavSP/discussions/157) for the language you'd like to see added

![License](https://img.shields.io/github/license/Yuukiy/JavSP)
[![LICENSE](https://img.shields.io/badge/license-Anti%20996-blue.svg)](https://github.com/996icu/996.ICU/blob/master/LICENSE)
![Python 3.8](https://img.shields.io/badge/python-3.8-green.svg)
[![Offline tests](https://img.shields.io/github/actions/workflow/status/Yuukiy/JavSP/offline.yml?label=offline%20tests)](https://github.com/Yuukiy/JavSP/actions/workflows/offline.yml)
[![Latest release](https://img.shields.io/github/v/release/Yuukiy/JavSP)](https://github.com/Yuukiy/JavSP/releases/latest)
[![996.icu](https://img.shields.io/badge/link-996.icu-red.svg)](https://996.icu)

## 功能特点

下面这些是一些已实现或待实现的功能，在逐渐实现和完善，如果想到新的功能点也会加进来。

- [x] 自动识别影片番号
- [x] 支持处理影片分片
- [x] 汇总多个站点的数据生成NFO数据文件
- [x] 推送和提交合并请求时自动运行离线测试
- [x] 多线程并行抓取
- [x] 下载高清封面
- [x] 基于AI人体分析裁剪素人等非常规封面的海报
- [x] 自动检查和更新新版本
- [x] 翻译标题和剧情简介
- [ ] 匹配本地字幕
- [ ] 使用小缩略图创建文件夹封面
- [ ] 保持不同站点间 genre 分类的统一
- [ ] 不同的运行模式（抓取数据+整理，仅抓取数据）
- [ ] 可选：所有站点均抓取失败时由人工介入

## 安装

- 想要快速上手？

	前往[软件发布页](https://github.com/Yuukiy/JavSP/releases/latest)下载最新版本的软件，无需安装额外工具，开箱即用

- 更喜欢源代码？

	请确保已安装 Python （此项目以 Python 3.8 开发）
	```
	git clone https://github.com/Yuukiy/JavSP.git
	cd JavSP
	pip install -r requirements.txt
	python JavSP.py
	```

## 使用

软件开箱即用，首次运行时会在软件目录下生成默认的配置文件 ```config.ini```。如果想让软件更符合你的使用需求，也许你需要更改配置文件:

> 以任意文本编辑器打开 ```config.ini```，根据各个配置项的说明选择你需要的配置即可。

此外软件也支持从命令行指定运行参数（命令行参数的优先级高于配置文件）。运行 ```JavSP -h``` 查看支持的参数列表

更详细的使用说明请前往 [JavSP Wiki](https://github.com/Yuukiy/JavSP/wiki) 查看

如果使用的时候遇到问题也欢迎给我反馈😊

### 批量整理和重试

建议先预览。以下命令都从同一工作目录运行，路径按实际情况替换。

```bash
python JavSP.py -i "/media/inbox" --dry-run
python JavSP.py -i "/media/inbox" --resume
python JavSP.py -i "/media/inbox" --retry-failed --refresh-cache
```

| 选项 | 行为 |
| --- | --- |
| `--dry-run` | 抓取并预览目标路径。仍可能联网、翻译和写日志，跳过图片下载、媒体写入、移动和任务库写入。 |
| `--resume` | 跳过已成功且视频、NFO、海报和封面仍存在的任务。新任务、失败任务和中断任务会重新处理。 |
| `--retry-failed` | 只处理上次明确记录为失败的任务，和 `--resume` 互斥。 |
| `--refresh-cache` | 所选任务跳过旧元数据缓存，重新请求站点。修改命名规则或字段优先级后，去掉 `--resume` 可重新生成已有结果。 |

程序在启动目录生成 `.javsp.sqlite3`。其中包含本地路径、错误信息和影片元数据，请勿公开分享。任务按番号、来源类型、原路径、源文件大小和修改时间、输出目录以及是否移动来匹配。续刮以影片为单位，处理本次扫描还能找到的文件。已移动出扫描范围的影片不会被重新处理。意外断电后如有分片散落在两个目录，请先检查 `FileMove.log` 和实际文件，再继续整理。

`--only-fetch` 回写 JSON 时保留失败和跳过的输入记录，成功记录包含 `info.title`。预览时保持原 JSON 不变。

### 并发、缓存和优先级

旧配置会先备份为 `.bak` 再补齐默认项。以下项目位于 `[Crawler]`。

| 配置 | 默认值 | 含义 |
| --- | --- | --- |
| `parallel_movies` | 1 | 同时处理的影片数 |
| `workers` | 12 | 抓取线程数及统一请求接口的并发上限 |
| `site_workers` / `site_interval` | 2 / 0.2 | 每个抓取器及每个主机分别限制并发和启动间隔，间隔单位为秒 |
| `movie_timeout` | 0 | 单片等待元数据的秒数。0 使用 `retry × timeout`，默认 30 秒。翻译、图片和文件操作单独计时。 |
| `early_stop` | no | 开启后，优先来源返回且必需字段和封面齐全时可提前结束，部分可选字段和备用封面可能缺失。 |
| `failure_limit` / `cooldown` | 3 / 60 | 同一抓取器连续发生网络故障或访问受限后暂停的阈值和秒数。未找到影片不计入故障。 |
| `cache_ttl` | 86400 | 按站点和番号复用元数据的秒数。0 关闭元数据缓存，仍保留任务记录。 |

超时或提前结束后，程序取消排队中的任务并忽略迟到结果。已在运行的网络请求可能继续到返回或自身超时。日志汇总本次影片、站点及 JavDB API 的处理次数、成功率和平均耗时，站点成功数包含缓存命中。

在 `[FieldPriority]` 中可以分别设置 `title`、`actress`、`plot`、`score`、`genre`、`cover` 和 `big_cover`。这里仅调整已启用来源的合并顺序；最终封面和评分还有下述规则。

正式刮削普通番号或有效 CID 时，优先尝试 FANZA 官方封面原图（如 `pics.dmm.co.jp` 的 `pl.jpg`），无需修改 `[CrawlerSelect]`，不会改变标题、评分或剧照来源。显式 CID（含 `123_0456` 形状）在元数据回退到普通番号后仍可用于封面；带 `-U` / `-UC` 等标记、且与原番号吻合的 `h_` 厂商 CID 也可单独用于封面，不改变原有番号识别、裁剪和标签。没有可信 CID 或官方素材路径时，通过 FANZA 搜索按完整番号匹配（允许厂商前缀和数字补零），不取首条或冲突结果。FC2、Getchu、Gyutto、原生无码等不适用类型仍使用原逻辑。

官方查找和下载共用最多 3 秒的额外等待预算（若 `[Network] timeout` 更短则从其设置），沿用现有代理和主机节流。首选请求独立限并发、不重试；请求挂起也不占用其他域名的原下载通道。无匹配、拒绝、超时或图片无效时，其他封面仍按原顺序尝试：`use_big_cover` 开启时先试高清候选，再试普通候选，仍遵守字段优先级和 `ignore_javdb_cover`。若同一张官方图也在原候选中，且首选仅因预算用尽或临时网络故障未能验证，只有在其他候选都失败后才将其交回原下载逻辑一次，不重复尝试 HTTP/HTTPS 别名。该同源候选仍须通过与首选相同的 JPEG 完整性、大小和占位图校验才能写入；已确认无效的图不会回流。`--dry-run` 不下载封面；若必需字段 `cover` 只可能由 FANZA 补齐，预览仅检查是否能找到候选地址。

最终评分优先使用 JavDB 抓取器已取得的有效评分，不重复查询。若 JavDB 抓取器未启用或未取得有效评分，则查询 `javdb.com` 的匿名搜索页，无需 Cookie 或 JWT。只有番号精确匹配且有有效评分时才用该评分（5 分制乘 2）；未找到、无人评价或请求/解析失败时，保留按 `[FieldPriority]` 和抓取顺序合并出的评分。

整理时先在目标目录内暂存图片与 NFO。成功时更新同名元数据，已有视频同名时停止移动。发生异常时按相反顺序恢复已移动的分片及旧元数据。请确保每部影片的输出路径互不冲突，尤其是使用通用文件名 `movie.nfo` 时。

## 问题反馈

如果使用中遇到了 Bug，请[前往 Issue 区反馈](https://github.com/Yuukiy/JavSP/issues)（提问前请先搜索是否已有类似问题）


## 参与贡献

此项目不需要捐赠。如果你想要帮助改进这个项目，欢迎通过以下方式参与进来（并不仅局限于代码）：

- 帮助撰写和改进Wiki

- 帮助完善单元测试数据（不必非要写代码，例如如果你发现有某系列的番号识别不准确，总结一下提issue也是很好的）

- 帮助翻译 genre

- Bugfix / 新功能？欢迎发 Pull Request

- 要不考虑点个 Star ?（我会很开心的）


## 许可

此项目的所有权利与许可受 GPL-3.0 License 与 [Anti 996 License](https://github.com/996icu/996.ICU/blob/master/LICENSE_CN) 共同限制。此外，如果你使用此项目，表明你还额外接受以下条款：

- 本软件仅供学习 Python 和技术交流使用

- 请勿在微博、微信等墙内的公共社交平台上宣传此项目

- 用户在使用本软件时，请遵守当地法律法规

- 禁止将本软件用于商业用途


---

![Star History Chart](https://api.star-history.com/svg?repos=Yuukiy/JavSP&type=Date)
