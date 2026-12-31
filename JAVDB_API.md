# JavDB App 私有 API 文档

> 面向 AI / 开发者的可直接调用参考。**不要爬 `javdb.com` 网页**（有 Cloudflare 盾），一律走 App 后端 API。
>
> 本版基于 **App 1.9.44.21**（2026-12-10 发布，Flutter/Dart 3.14）重新逆向并实测。
> 旧版文档备份：`javdb-api.md.bak-old`；搜索/详情等接口现在必须带账号 JWT。

---

## 0. 重要变化（1.9.44 实测）

| 变化 | 说明 |
|---|---|
| **新增 v2 设备签名** | 请求头 `X-JD-Device` + `X-JD-Ts` + `X-JD-Nonce` + `X-JD-Sign`；首次需注册设备领取 `device_id`/`device_secret` |
| **App 内搜索/详情改为登录制** | 匿名调用 `/v2/search`、`/v4/movies/{id}`、`/v1/movies/{id}/magnets`、`/v1/tags`、`/v1/rankings/*` 等返回 `JWTVerificationError`，必须带 `authorization: Bearer <token>` |
| **仍可匿名的端点** | `/v1/about`、`/v1/startup`、`/v1/movies/latest`、`/v1/actors/{id}`、`/v1/movies/{id}/reviews` |
| **登录需要图形验证码** | `POST /api/v1/auth/captcha` 取验证码 → `POST /api/v1/sessions`（multipart）提交账号密码 + 验证码 |
| **图片 CDN 域名变更** | 现多返回 `https://tp.mllsh.com/rhe951l4q/...`；旧 `tp.spfcas.com` 也见过；`c0.jdbstatic.com` 仍 403 |

`scripts/javdb_fetch.py` 已升级为支持 v2 设备签名 + 验证码登录流程。

---

## 1. 一句话结论

| 你要的东西 | 怎么拿 |
|---|---|
| 按番号搜影片 | `GET /api/v2/search?q=ABP-001&type=movie`（**需 JWT**） |
| 影片完整元数据（标签、演员、导演、片商、系列、评分…） | `GET /api/v4/movies/{id}`（**需 JWT**） |
| 评论 | `GET /api/v1/movies/{id}/reviews`（匿名可） |
| 磁力链接 | `GET /api/v1/movies/{id}/magnets`（**需 JWT**） |
| 演员资料 + 标签统计 | `GET /api/v1/actors/{id}`（匿名可） |
| 标签字典（全部分类） | `GET /api/v1/tags?type=0`（**需 JWT**） |
| 最新影片 | `GET /api/v1/movies/latest?page=1&limit=20`（匿名可） |

**注意**：搜索接口只返回列表摘要，**不含 tags/actors**。要标签和演员必须再调 `/api/v4/movies/{id}`。

---

## 2. 鉴权

### 2.1 公共请求头

```
user-agent: Dart/3.5 (dart:io)
accept-language: zh-TW
```

### 2.2 v2 设备签名（新，推荐）

从 `libsecurity.so` 逆向得到，App 通过 `commonTool` MethodChannel 调用：

| JNI 方法 | 值 |
|---|---|
| `SecurityUtil.apiKeyIdV2()` | `zgderkluz0` |
| `SecurityUtil.getSecret()` | APK 签名证书 DER hex 前 5 位 = `30820`（旧 v1 密钥派生用） |
| `SecurityUtil.apiSignV2(msg)` | `HMAC-SHA256(key=下方 64 字节 hex, msg)` 小写 hex |

```
HMAC_KEY = e1184d85e8e82e466ecc6d6932462eeae0ef6856f15288222234d107b1f812b6
KEY_ID   = zgderkluz0
```

> 反编译确认：`apiSignV2` 内部把 `HMAC_KEY` 的 `key^0x36` / `key^0x5c` 两个 64 字节块拼成标准 HMAC-SHA256。

#### 2.2.1 设备注册

```
POST /api/v2/devices
content-type: application/json
X-JD-Key: zgderkluz0
X-JD-Ts: <unix秒>
X-JD-Nonce: <24位随机 [A-Za-z0-9]>
X-JD-Sign: <签名>
```

请求体（紧凑 JSON，键顺序如下）：

```json
{"platform":"android","app_version":"official","app_version_number":"1.9.44"}
```

签名原文（8 行，`\n` 连接，**注意路径包含 `/api/`**）：

```
JD2
POST
/api/v2/devices

<sha256_hex(body)>
<ts>
<nonce>
zgderkluz0
```

成功响应：

```json
{
  "success": 1,
  "data": {
    "device_id": "zgderkluz0.xxxxxxxxxxxxxxxxxxxxxxxx",
    "device_secret": "<64位hex>",
    "server_time": 1797260554
  }
}
```

保存 `device_id` / `device_secret`；App 把 secret 用 Android Keystore 加密后存在 SharedPreferences 键 `apiV2DeviceSecret`，device_id 键 `apiV2DeviceId`。

#### 2.2.2 普通 API 请求签名

请求头：

```
X-JD-Device: <device_id>
X-JD-Ts: <unix秒>
X-JD-Nonce: <24位随机串>
X-JD-Sign: <签名>
```

若已登录再加：

```
authorization: Bearer <token>
```

签名原文（8 行）：

```
JD2
<METHOD 大写>
<完整路径，含 /api/ 前缀，如 /api/v2/search>
<raw query string，不含 ?；无则为空行>
<sha256_hex(body 字节)；GET 无 body 时为 sha256("")=e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855>
<ts>
<nonce>
<device_id>
```

`X-JD-Sign = HMAC-SHA256(device_secret, 上述原文).hexdigest()`

**已实测**：
- 注册后 `GET /api/v1/about` 用上述头返回 `success:1`；
- `GET /api/v2/search?...` 用上述头通过签名校验（无 JWT 返回 `JWTVerificationError`）；
- 未注册/伪造设备返回 `DeviceExpired`；
- 签名失败返回 `InvalidSignature`（HTTP 400）。

#### 2.2.3 签名失败处理

App 行为（`api_signer.dart`）：
- 若设备就绪失败/超时，回退旧 v1 签名；
- 若返回 `DeviceExpired` / `InvalidAppKey` 会重新注册设备（带冷却时间）；
- `ClockSkew` 会按响应 `server_time` 校正本地时钟再重试。

### 2.3 v1 旧签名（登录/验证码接口仍可用）

```
signature = "{unix_seconds}.lpw6vgqzsp.{md5_hex}"
md5_hex   = MD5( unix_seconds + SECRET )   # 小写 hex
```

请求头（实测服务端大小写不敏感，同时带两个最稳）：

```
jdsignature: <签名>
jdSignature: <签名>
```

`SECRET`（64 字节 hex 串，原文粘贴）：

```
71cf27bb3c0bcdf207b64abecddc970098c7421ee7203b9cdae54478478a199e7d5a6e1a57691123c1a931c057842fb73ba3b3c83bcd69c17ccf174081e3d8aa
```

> 当前实测：`/api/v1/auth/captcha`、`/api/v1/sessions` 用旧签名直接可用；`/api/v1/about`、`/api/v1/movies/latest` 等匿名端点也可用。可作 v2 不可用时的回退。

### 2.4 账号登录（JWT）

App 登录两步：

1. 获取图形验证码：

```
POST /api/v1/auth/captcha
content-type: application/x-www-form-urlencoded (或 multipart)
```

带公共参数（`platform=android`、`app_version=official`、`app_version_number=1.9.44`、`app_channel=official`、`device_uuid`、`device_model`、`device_name`、`system_version`）+ 签名。

响应：

```json
{
  "success": 1,
  "data": {
    "captcha_type": "image",
    "captcha_key": "tNR1BV--huTzItjvoRXJne8BscqVThFR",
    "image": "<base64 GIF>",
    "expires_in": 300
  }
}
```

2. 提交登录（**multipart/form-data**）：

```
POST /api/v1/sessions
content-type: multipart/form-data; boundary=...
```

表单字段：

| 字段 | 值 |
|---|---|
| username | 账号 |
| password | 密码 |
| captcha_key | 上一步返回的 key |
| captcha | 验证码（5 位小写字母） |
| app_version | `official`（登录协议覆盖用） |
| app_version_number | `1.9.44` |
| platform / device_uuid / device_model / device_name / system_version / app_channel | 公共参数 |

成功响应 `data.token` 或 `data.access_token`；后续请求头：

```
authorization: Bearer <token>
```

常见失败：`InvalidCaptcha`（驗證碼錯誤，請重新輸入）、`NonExistentUser`、`JWTVerificationError`。

> `javdb_fetch.py` 提供 `--login USER PASS` → 打印 `image_path`/`captcha_key` → 人工看图后 `--login-submit CODE` 完成登录并缓存 token；也可 `--token` 直接写入已有 JWT。

### 2.5 响应外壳

成功：

```json
{ "success": 1, "action": null, "message": null, "data": { ... } }
```

失败（路由正确时 HTTP 200；签名错多为 400）：

```json
{ "success": 0, "action": "JWTVerificationError", "message": "請登錄帳號", "data": null }
```

常见 `action`：

| action | 含义 |
|---|---|
| `ParameterInvalid` | 缺参数/参数非法 |
| `InvalidSignature` | 签名无效（v2 错误时 HTTP 400） |
| `InvalidAppKey` | 设备注册接口 AppKey 不对 |
| `DeviceExpired` | `X-JD-Device` 对应设备无效/过期 |
| `JWTVerificationError` | 需要登录或 token 失效 |
| `InvalidCaptcha` | 图形验证码错误 |
| `ClockSkew` | 本地时钟偏差 |

---

## 3. 通用约定

### Base URL

```
https://jdforrepam.com/api
```

不存在的路径返回 **404 HTML**；参数/鉴权错误返回 JSON。

### 分页

列表类参数：`page`（从 1 开始）、`limit`；响应里 `current_page`，无 `total_pages`/`total`，翻页看本页条数 < limit。

### 图片 URL 与解密

返回的图片域名多为 `https://tp.mllsh.com/rhe951l4q/...`（新）或 `https://tp.spfcas.com/rhe951l4q/...`（旧）。`c0.jdbstatic.com` 直链目前 403。

`tp.*` 图片 CDN 返回的是「首字节 = key，其余字节 XOR key」的混淆字节流，需解密后再当作 JPEG/PNG 使用：

```python
def decrypt_cdn_image(data: bytes) -> bytes:
    key = data[0]
    return bytes(b ^ key for b in data[1:])
```

需要重写域名时（注意 c0 可能 403）：

```python
re.sub(r"https://[^/]+/[A-Za-z0-9]+(?=/)", "https://c0.jdbstatic.com", url or "")
```

### 磁力 `size` 单位

**MB**。

---

## 4. 端点详情

### 4.1 搜索 — `GET /v2/search`（需 JWT）

参数：`q`（必填）、`type`（`movie`/`actor`/`series`/`maker`/`director`/`code`/`list`/`star`/`tag`）、`page`、`limit`、`movie_type=all`、`from_recent=false`、`movie_filter_by=all`、`movie_sort_by=relevance`。

`movies[]` 摘要字段：

```json
{
  "id": "E2630", "number": "ABP-001",
  "title": "...", "origin_title": "...",
  "thumb_url": "https://tp.mllsh.com/rhe951l4q/small_covers/e2/E2630.jpg",
  "cover_url": "https://tp.mllsh.com/rhe951l4q/covers/e2/E2630.jpg",
  "duration": 120, "magnets_count": 33,
  "can_play": true, "play_subtitle": 1,
  "has_preview_video": true, "has_cnsub": true, "has_preview_images": true,
  "release_date": "2013-06-01", "new_magnets": false,
  "first_magnets": null, "preview_images": []
}
```

`type=actor/series/maker/director/code/list` 返回对应 `actors[]/series[]/makers[]/...` 列表，字段 `id/name/type/videos_count` 等。

### 4.2 影片详情 — `GET /v4/movies/{id}`（需 JWT）

`{id}` 是内部短 ID（如 `E2630`，新算法如 `4DOAwR`），**不是番号**。

`data.movie` 关键字段：`id/number/title/origin_title/summary/score/reviews_count/comments_count/release_date/duration/magnets_count/thumb_url/cover_url/preview_images/preview_video_url/tags[{id,name}]/actors[{id,name,gender,avatar_url}]/director_name/maker_name/publisher_name/series_name/relative_movies/actor_movies/top_rankings`。`gender` 0=女优，1=男优。

流程：`/v2/search` 拿 `id` → `/v4/movies/{id}` 拿标签/演员。

### 4.3 评论 — `GET /v1/movies/{id}/reviews`（匿名可）

参数：`page`、`sort_by=hotly`、`limit`。返回 `data.reviews[]`（`score` 1–5、`content`、`username`、`likes_count`、`created_at` 等）。

### 4.4 磁力 — `GET /v1/movies/{id}/magnets`（需 JWT）

返回 `data.magnets[]`：`name/hash/size(MB)/cnsub/hd/files_count/created_at/pikpak_url`。磁力自拼 `magnet:?xt=urn:btih:{hash}`。

### 4.5 相关清单 — `GET /v1/lists/related`

参数：`movie_id` 必填、`page`、`limit`；返回 `data.lists[]`。

### 4.6 排行 — `GET /v1/rankings/playback`（需 JWT）

参数：`period`（daily/weekly/monthly）、`filter_by`；返回 `data.movies[]`。

### 4.7 Top250 — `GET /v1/movies/top`（需 JWT）

参数：`start_rank=1&type=all&type_value=&ignore_watched=false&page=&limit=`。

### 4.8 登录 — `POST /v1/sessions`

见 §2.4（multipart，带验证码）。

### 4.9 演员详情 — `GET /v1/actors/{id}`（匿名可）

返回 `data.share_info`、`has_collected`、`actor`（`id/type/avatar_url/name/name_zht/other_name/videos_count` 等）、`filter_tags`、`tags`（按作品数量统计）。

未找到独立的演员作品列表 API；可用 `/v4/movies/{id}` 的 `actor_movies`、`/v2/search?q=<演员名>&type=movie` 或网页。

### 4.10 标签字典 — `GET /v1/tags?type=0`（需 JWT）

返回按 `category_id` 分组的标签：`main/year/subject/role/cloth/body/behavior/play_method/category/duration`。

### 4.11 启动信息 — `GET /v1/startup`（匿名可）

需参数 `platform=android`、`app_version=official`、`app_version_number=1.9.44`、`app_channel=official`、`device_uuid`、`device_model`、`device_name`、`system_version`；返回 `splash_ad/user/backup_domains_data/settings/recent_keywords/...`。

### 4.12 关于 — `GET /v1/about`（匿名可）

返回官网/备用域名/App 下载/Telegram。

### 4.13 最新影片 — `GET /v1/movies/latest`（匿名可）

参数 `page`、`limit`；返回 `data.movies[]` 摘要。

### 4.14 设备注册 — `POST /v2/devices`

见 §2.2.1。成功返回 `data.device_id/device_secret/server_time`。

---

## 5. App 1.9.44.21 全量接口路径（REA/strings 提取）

Base 前缀均为 `/api`，共 99 条：

```
/v1/about                        /v1/users
/v1/actors                       /v1/users/additional
/v1/actors/{id}                  /v1/users/batch_remove_recent_viewed
/v1/actors/batch_uncollection    /v1/users/change_password
/v1/actors/recommend             /v1/users/change_username
/v1/ads                          /v1/users/collected_actors
/v1/ads/splash_log               /v1/users/collected_codes
/v1/advanced_search              /v1/users/collected_directors
/v1/advanced_search/suggestions  /v1/users/collected_lists
/v1/articles/{id}                /v1/users/collected_makers
/v1/auth/captcha                 /v1/users/collected_series
/v1/auth/password_reset          /v1/users/feedback
/v1/auth/password_reset_code     /v1/users/promotion_logs
/v1/auth/signup                  /v1/users/recent_viewed
/v1/auth/signup_code             /v1/users/transaction_logs
/v1/client_logs                  /v1/users/unpaid_tickets
/v1/codes/{id}                   /v1/wallets
/v1/directors                    /v1/wallets/bind_withdraw_account
/v1/directors/{id}               /v1/wallets/binded_withdraw_accounts
/v1/feedbacks                    /v1/wallets/rebate_logs
/v1/following_tags               /v1/wallets/send_verification_email
/v1/following_tags/{id}          /v1/wallets/sfpay_banks
/v1/following_tags/batch_destroy /v1/wallets/unbind_withdraw_account/{id}
/v1/following_tags/batch_push    /v1/wallets/usdt_chain_types
/v1/following_tags/presets       /v1/wallets/verify_email
/v1/helps                        /v1/wallets/withdraw_logs
/v1/lists                        /v2/devices
/v1/lists/{id}                   /v2/logs/activated
/v1/lists/related                /v2/movies/{id}
/v1/lists/simple                 /v2/movies/followed
/v1/logs/movie_played            /v2/plans/payment_order
/v1/magnet_apps                  /v2/search
/v1/makers                       /v2/search_image
/v1/makers/{id}                  /v2/tags
/v1/movies/{id}/magnets          /v2/users/{id}
/v1/movies/{id}/reviews          /v2/users/notifications
/v1/movies/latest                /v2/users/read_notifications
/v1/movies/lucky                 /v2/users/review_movies
/v1/movies/may_also_like         /v2/wallets/withdraw
/v1/movies/recommend             /v3/plans
/v1/movies/recommend_periods     /v3/plans/payment_order
/v1/movies/tags                  /v4/movies/{id}
/v1/movies/top                   /v4/plans
/v1/publishers/{id}
/v1/rankings                     /v1/search_magnet
/v1/rankings/actors              /v1/series
/v1/rankings/playback            /v1/series/{id}
/v1/reviews/discover             /v1/series/letters
/v1/reviews/ranking              /v1/sessions
                                 /v1/startup
```

> 调用前记住：`/v1/sessions`、`/v1/auth/*`、`/v2/devices` 是 POST；其余多为 GET。

---

## 6. 完整可用示例（Python）

`scripts/javdb_fetch.py` 已实现全部逻辑，核心片段：

```python
import hashlib, hmac, json, secrets, string, time, urllib.parse, urllib.request

BASE = "https://jdforrepam.com"
HMAC_KEY = "e1184d85e8e82e466ecc6d6932462eeae0ef6856f15288222234d107b1f812b6"
KEY_ID = "zgderkluz0"

def v2_register():
    body = json.dumps({"platform":"android","app_version":"official","app_version_number":"1.9.44"},
                      separators=(",",":")).encode()
    ts = str(int(time.time()))
    nc = "".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(24))
    canonical = "\n".join(["JD2","POST","/api/v2/devices","",
                           hashlib.sha256(body).hexdigest(), ts, nc, KEY_ID])
    sign = hmac.new(HMAC_KEY.encode(), canonical.encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request(BASE + "/api/v2/devices", data=body, method="POST", headers={
        "user-agent":"Dart/3.5 (dart:io)", "accept-language":"zh-TW", "content-type":"application/json",
        "X-JD-Key":KEY_ID, "X-JD-Ts":ts, "X-JD-Nonce":nc, "X-JD-Sign":sign})
    return json.loads(urllib.request.urlopen(req, timeout=20).read())["data"]

def signed_get(path, params, device, token=None):
    qs = urllib.parse.urlencode(params)
    ts = str(int(time.time()))
    nc = "".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(24))
    canonical = "\n".join(["JD2","GET",path,qs,hashlib.sha256(b"").hexdigest(),
                           ts,nc,device["device_id"]])
    sign = hmac.new(device["device_secret"].encode(), canonical.encode(), hashlib.sha256).hexdigest()
    headers = {"user-agent":"Dart/3.5 (dart:io)","accept-language":"zh-TW",
               "X-JD-Device":device["device_id"],"X-JD-Ts":ts,"X-JD-Nonce":nc,"X-JD-Sign":sign}
    if token: headers["authorization"] = "Bearer " + token
    url = BASE + path + (("?" + qs) if qs else "")
    return json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20).read())
```

登录后的查询流程：

```
1. 登录 -> token
2. GET /api/v2/search?q=ABP-001&type=movie&page=1&limit=20&...   （带 Bearer token + X-JD-* 头）
3. GET /api/v4/movies/{id}
```

CLI：

```bash
# 匿名
python3 javdb_fetch.py --about
python3 javdb_fetch.py --latest --limit 5
python3 javdb_fetch.py --device

# 登录（两步，验证码图片保存在 ~/.config/javdb_api/captcha.png）
python3 javdb_fetch.py --login 账号 密码
python3 javdb_fetch.py --login-submit abcde

# 自动 OCR 验证码登录（ddddocr，装在 /opt/data/.venv）
/opt/data/.venv/bin/python javdb_fetch.py --login-auto 账号 密码

# 登录后取数据
python3 javdb_fetch.py ABP-001 --magnets --reviews
python3 javdb_fetch.py --tags-dict
```

---

## 7. 已知限制 & 风险

| 项 | 说明 |
|---|---|
| **搜索/详情要登录** | 2026-12 实测 `/v2/search`、`/v4/movies/{id}` 无 JWT 返回 `JWTVerificationError`；只靠设备 v2 签名不够 |
| **验证码** | `/v1/auth/captcha` 返回 200x70 GIF 5 位小写字母，有效期 300s；需人工看或 OCR |
| **密钥可能失效** | 设备注册 HMAC_KEY/KEY_ID 来自 `libsecurity.so` 1.9.44.21；换版本需重新逆向 |
| **设备可能被清** | 新 device_secret 注册过多可能有限制；脚本缓存 device.json 复用，失效时自动重注册一次 |
| **限流** | 未公开阈值；串行 + 间隔 300–600ms |
| **404 vs JSON 错** | 路径不存在是 HTML 404；鉴权/参数错误是 200/400 JSON |
| **图片混淆** | `tp.mllsh.com` / `tp.spfcas.com` 图片流首字节为 key、其余 XOR |
| **v1 签名仍可用** | 登录/验证码与匿名端点可继续用旧 `jdsignature`；未来可能完全失效 |

---

## 8. 本仓库实现

App JWT 和网页 Cookie 用于现有的 JavDB 元数据抓取。若该抓取器未取得有效评分，JavSP 会尝试从 `javdb.com` 的匿名搜索页补评分，不需要登录凭据；查不到有效评分时保留合并结果。

| 文件 | 内容 |
|---|---|
| `web/javdb.py` | JavDB 抓取器：优先 App API（Bearer JWT + v2 设备签名），失败回退网页抓取；设备凭据自动注册并缓存 |
| `web/base.py` | `download()` 自动解密 `tp.mllsh.com` / `tp.spfcas.com` / `*.jdbstatic.com` 的 XOR 混淆图片 |
| `core/config.ini` | `[Crawler] javdb_token`（App 登录 JWT）、`javdb_device_file`（设备凭据缓存，默认 `javdb_device.json`）、`javdb_cookie`（网页回退 Cookie） |

在 JavSP 中使用：

1. 用上面的登录流程拿到 App JWT，填到 `config.ini` 的 `[Crawler] javdb_token = <JWT>`（也可用环境变量 `JAVDB_TOKEN`）。
2. `javdb_device_file` 留默认即可：首次请求会自动 `POST /api/v2/devices` 注册设备并写入该文件。
3. 配置了 `javdb_token` 时优先走 App API；token 失效或 API 失败且有 `javdb_cookie` 时回退网页抓取。
