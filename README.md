# kugou-to-bilibili

酷狗概念版分享歌单导出 + B 站智能搜歌匹配与批量收藏工具，帮助将酷狗歌单快速迁移至 B 站个人收藏夹。

---

## 功能特性

- **`kugou_export.py`（零第三方依赖）**
  - 解析酷狗概念版分享链接（含嵌套 `qrcode` 参数）或直接传入 `global_collection_id`（`collection_3_...`）。
  - 自动分页拉取歌单曲目，导出 `playlist.json`、`playlist.csv`（UTF-8 BOM，Excel 可直接打开）与 `playlist.txt`。
- **`bili_sync.py`**
  - **多种登录方式**：支持终端与图片二维码扫码登录（`login`），也支持手动传入浏览器 Cookie 登录（`login --cookie`）。
  - **WBI 签名搜索与多维候选打分**：综合标题精确/词干/重合度、歌手匹配、时长接近度、分区偏好、正负向关键词（过滤伴奏、翻唱、鬼畜、教学、琴谱、加速版等）、Live 现场意图识别以及播放量权重自动择优。
  - **可视核对预览**：实时保存 `match_results.json`，并导出 Excel 友好的 `match_preview.csv` 方便人工抽检与筛选。
  - **防风控保护**：
    - 搜索阶段内置静默限流探针检测，触发后按 90 / 180 / 300 / 480 秒阶梯冷却并刷新 `buvid` / WBI 指纹，恢复后自动重搜受影响的曲目；
    - 收藏阶段针对 HTTP 412 / `-412` / `-509` 自动退避（30 / 60 / 120 秒）并刷新指纹重试；
    - 支持周期性主动批次冷却（`--batch-pause-every` / `--batch-pause-sec`）。
  - **断点续传与智能收藏**：支持随时中断续传、线上收藏夹预去重、`--dry-run` 试运行预览、`--reverse` 倒序写入（使歌单第 1 首排在收藏夹顶部），以及超过单收藏夹容量阈值（默认 990）时自动分卷创建 `歌单名 (2)`，避开 B 站单个收藏夹 1000 视频上限。

---

## 环境要求与安装

- Python 3.10+
- 克隆仓库并安装依赖：

```bash
git clone https://github.com/whb1534347091-netizen/kugou-to-bilibili.git
cd kugou-to-bilibili
pip install -r requirements.txt
```

> 说明：仅运行 `kugou_export.py` 导出歌单时无需安装任何第三方依赖，Python 标准库即可运行；运行 `bili_sync.py` 需要 `requests`、`qrcode` 和 `Pillow`。

---

## 快速开始（四步完成迁移）

### 第一步：导出酷狗歌单

```bash
python kugou_export.py --url '<你的酷狗概念版分享链接>'
```

> 提示：
> - 分享链接中包含 `&` 符号，在 PowerShell 中请使用单引号 `'...'` 包裹（Bash / zsh 可使用单引号或双引号）。
> - 若在 Windows 下遇到 `python` 指向 `.cmd` 垫片导致含 `&` 的 URL 参数被截断，请改用完整的 `python.exe` 路径运行，或直接传入歌单 ID：`python kugou_export.py --url "collection_3_..."`。

执行完成后会在当前目录生成 `playlist.json`、`playlist.csv` 和 `playlist.txt`。

---

### 第二步：在 B 站搜索并匹配曲目

建议先小批量试跑前 10 首查看匹配效果，确认无误后再跑全量：

```bash
# 1. 试跑前 10 首（自动跳过已缓存结果）
python bili_sync.py match --limit 10

# 2. 全量匹配（支持断点续传，每首歌都会实时落盘）
python bili_sync.py match
```

如果歌单曲目较多（例如数百首以上），建议调大请求间隔并配合批次休息，降低触发搜索限流的概率：

```bash
python bili_sync.py match --delay 2.2 --batch-pause-every 70 --batch-pause-sec 60
```

若中途中断或有少数曲目未匹配成功，可随时重跑 `match` 断点续传，或单独补搜失败/低置信度曲目：

```bash
python bili_sync.py match --retry-failed
```

运行完成后可打开 `match_preview.csv` 核对每首歌匹配到的 B 站视频标题、时长、播放量与链接。

---

### 第三步：登录 B 站账号

#### 方式 A：扫码登录（推荐）

```bash
python bili_sync.py login
```

运行后会在终端打印二维码，同时生成 `bili_login_qr.png`（Windows 下会自动尝试弹出图片），使用手机 B 站 App 扫码确认即可。登录凭据默认保存在本地 `bili_auth.json`。

#### 方式 B：手动粘贴 Cookie

```bash
python bili_sync.py login --cookie "SESSDATA=...; bili_jct=...; DedeUserID=..."
```

查看或手动新建收藏夹：

```bash
python bili_sync.py folders
python bili_sync.py folders --create "我的音乐歌单"
```

---

### 第四步：批量加入 B 站收藏夹

建议先用 `--dry-run` 预览确认无误后再正式写入：

```bash
# 1. 试运行预览（不写入任何收藏夹）
python bili_sync.py collect --folder-name "我的音乐歌单" --reverse --dry-run

# 2. 正式批量收藏（若不存在该名称的收藏夹会自动创建）
python bili_sync.py collect --folder-name "我的音乐歌单" --reverse
```

如果希望写入已有的指定收藏夹，可先通过 `folders` 查询 `media_id`：

```bash
python bili_sync.py collect --media-id <收藏夹media_id> --reverse
```

对于百首以上的大歌单，推荐放慢写入节奏以降低触发 HTTP 412 风控的概率：

```bash
python bili_sync.py collect --folder-name "我的音乐歌单" --reverse --delay 3 --batch-pause-every 55 --batch-pause-sec 90
```

---

## 常用参数速查

### `kugou_export.py`

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--url` | 必填 | 酷狗概念版分享链接或 `global_collection_id`（`collection_3_...`） |
| `--outdir` | 脚本所在目录 | 导出文件保存目录 |
| `--pagesize` | `300` | 分页拉取每页曲目数量 |

### `bili_sync.py match`

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--playlist` | `playlist.json` | 输入歌单 JSON 路径 |
| `--out` | `match_results.json` | 匹配结果缓存 JSON 路径 |
| `--preview-csv` | `match_preview.csv` | 匹配明细预览 CSV 路径 |
| `--start` / `--end` | `1` / `0` | 曲目序号范围（`--end 0` 表示直到末尾） |
| `--limit` | `0` | 本次最多新搜索曲目数（`0` 表示不限） |
| `--delay` | `1.2` | 每首歌搜索基础间隔秒数 |
| `--min-score` | `25.0` | 高置信度匹配最低分数阈值 |
| `--batch-pause-every` | `70` | 每连续搜索多少首主动休息一次（`0` 关闭） |
| `--batch-pause-sec` | `60.0` | 批次主动休息秒数 |
| `--retry-failed` | 关闭 | 仅重新搜索非 `matched` 状态的曲目 |
| `--force` | 关闭 | 忽略已有缓存全部重新搜索 |

### `bili_sync.py collect`

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--matches` | `match_results.json` | 匹配结果 JSON 路径 |
| `--state` | `collect_state.json` | 断点续传状态文件路径 |
| `--media-id` | `0` | 指定已有目标收藏夹 `media_id` |
| `--folder-name` | `""` | 按名称查找或自动创建收藏夹（默认使用歌单名） |
| `--private` | 关闭 | 自动创建收藏夹时设为私密 |
| `--auto-split` / `--no-auto-split` | 开启 | 超出单收藏夹阈值时自动新建分卷收藏夹 |
| `--max-per-folder` | `990` | 触发自动分卷的单收藏夹视频数阈值 |
| `--min-score` | `25.0` | 仅收藏达到该分数的匹配结果 |
| `--include-low-confidence` | 关闭 | 一并收藏 `low_confidence` 状态曲目 |
| `--reverse` | 关闭 | 倒序添加到收藏夹，使歌单第 1 首排在最顶部 |
| `--limit` | `0` | 本次最多新增收藏数（`0` 表示不限） |
| `--delay` | `1.3` | 每次收藏请求基础间隔秒数 |
| `--batch-pause-every` | `60` | 每连续新增收藏多少首主动休息一次（`0` 关闭） |
| `--batch-pause-sec` | `90.0` | 批次主动休息秒数 |
| `--dry-run` | 关闭 | 仅预览待收藏列表，不实际写入 |

---

## 移动端听歌建议

歌单全部同步到 B 站收藏夹后，在手机端可搭配支持直接播放 B 站收藏夹的第三方开源音乐播放器使用（例如 [BBPlayer](https://github.com/bbplayer-app/BBPlayer)），即可直接作为纯净歌单播放器听歌。

---

## 安全与隐私提醒

- `bili_auth.json` 包含你的 B 站登录凭据（`SESSDATA`、`bili_jct` 等 Cookie）；
- `bili_login_qr.png`、`playlist.*`、`match_results.json`、`match_preview.csv` 与 `collect_state.json` 属于本地运行与个人歌单数据；
- 本仓库 `.gitignore` 已默认忽略上述全部文件，请勿将凭据或个人数据提交到公开仓库或分享给他人。

---

## 免责声明与开源协议

- 本项目仅供个人学习、技术研究与个人歌单备份迁移使用，请合理控制请求频率并遵守相关平台的服务条款。
- 基于 [MIT License](LICENSE) 开源。
