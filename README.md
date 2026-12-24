# 电商评论采集器（当当 / 唯品会 / 淘宝）

面向「电商虚假信息检测」课程项目的**真实评论采集代码**。三份脚本覆盖当当网、唯品会、淘宝三个经实测可采的平台，输出**完全统一的 24 列**，便于六人分工后合并数据集。

所有接口、参数、签名与安全速率均来自 2026-12-24 的实际验证轮，不是推测；代码与该验证轮的接口和速率一致。京东、抖音电商在验证轮中评论接口全链路被拦（0 条评论），因此不在本仓库内。

> **合规声明**：仅供课程研究使用。脚本强制单线程、固定安全间隔，检测风控后立即停止，**不做并发、不压测、不缩短 sleep、不绕过验证码/签名/WAF**。采集前请自行确认目标站点的 robots.txt 与用户协议。

---

## 1. 是否需要登录

| 平台 | 是否需要登录 | 说明 |
| --- | --- | --- |
| 当当 | **否** | 商品页（GBK）、`r=comment/list`、`r=callback/score-service` 均为匿名接口，验证轮 13 个 `ok` 字段全部匿名取得。当前可能遇到阿里云 WAF 的 JS 挑战／滑动验证，属**边缘层 IP／客户端指纹风控，不是登录墙，登录无法豁免**；脚本会检测并立即停止 |
| 唯品会 | **否** | 评论与搜索均为公开 JSONP。`--state` 只是可选地补 `mars_cid` cookie，不提供也能匿名尝试 |
| 淘宝 | **是（用已导出的登录态，不必每次重新登录）** | 签名 `sign=md5(_m_h5_tk前32 & t & 12574478 & data)` 的 token 与 `cookie2/_nk_/lgc/tracknick/sgcookie/uc1/_l_g_` 来自浏览器登录会话导出的 Playwright `storage_state` JSON。商详字段 `sellerId/shopName/deliveryFromAddr/starNum` 也只在登录态响应中出现。token 过期才需重新登录导出 |

**如何导出淘宝登录态**（用 Playwright 有头浏览器登录后保存）：

```python
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=False)
    ctx = b.new_context()
    ctx.new_page().goto("https://login.taobao.com/")
    input("在浏览器中完成登录后按回车 > ")   # 人工登录
    ctx.storage_state(path="login_live_state.json")
    b.close()
```

脚本只读该文件、不保存凭证、不读取浏览器 Profile。**不要把登录态文件提交到本仓库**（已由 `.gitignore` 排除）。

---

## 2. 三平台接口链路

| 平台 | 链路 | 验证轮实测 |
| --- | --- | --- |
| 当当 | `http://product.dangdang.com/{pid}.html`（GBK，内嵌 `var prodSpuInfo`）→ `http://product.dangdang.com/index.php?r=comment/list`（UTF-8 JSON，每页 10 条 HTML 片段）＋ `r=callback/score-service`（店铺总分） | 3 个真实商品约 50 条评论；20 字段 `ok 13 / derived 4 / absent 3` |
| 唯品会 | `https://mapi.vip.com/vips-mobile/rest/shopping/pc/search/product/rank`（取 pid）→ `https://mapi.vip.com/vips-mobile/rest/content/reputation/queryBySpuId_for_pc`（JSONP，每项含 `reputation` / `reputationProduct` / `reputationUser`） | 120 个 pid、**100 条唯一评论 / 2 商品 / 8 请求**；原 30 列中 19 列 100% 填充 |
| 淘宝 | `https://h5api.m.taobao.com/h5/mtop.taobao.rate.detaillist.get/6.0/`（20 条/页）；可选 `mtop.taobao.pcdetail.data.get/1.0` 增强商详字段 | 3 页 **60 条真实评论**；20 字段 `ok 15 / derived 1 / login 1 / absent 3` |

关键参数与签名（已写进代码，勿改）：

- 当当 `comment/list` 必带 `productId / categoryPath / mainProductId / mediumId / pageIndex / sortType=1 / filterType=1 / isSystem=1 / tagId=0 / tagFilterCount=0 / template=publish|cloth`。
- 唯品会 `callback=getMerchandiseDroplets1` 与 `getCommentDataCb`，`api_key=70f71280d5d547b2a7bb370a529aeea1`。
- 淘宝 `data` 的键必须是 **`auctionNumId`**（不是 `itemId`），版本号必须 **6.0**，`appKey=12574478`，token 与 `h5api.m.taobao.com` 域必须匹配。签名依据开源项目 `LeapYa/taobao-review-crawler`。

---

## 3. 统一字段规格（24 列）

三份脚本输出**相同列名、相同顺序**的 CSV（`utf-8-sig`）、同名 `.jsonl`，并生成 `*_stats.json` 记录逐列填充数。取不到的字段一律写字符串 `NA`（不是空串），便于统计缺失率。

| # | 列名 | 中文含义 | 来源／口径 |
| --- | --- | --- | --- |
| 1 | `platform` | 平台 | `dangdang` / `taobao` / `vip` |
| 2 | `record_id` | 记录主键 | `平台缩写 + md5(平台\|商品\|评论)[:16]`，用于跨平台去重 |
| 3 | `crawl_time` | 采集时间 | ISO 8601，+08:00 |
| 4 | `shop_id` | 商户编号 | 当当 `shopId`/`ddShopId`；淘宝 `sellerId`/`shopId`；唯品会 `brandSn`（品牌编号） |
| 5 | `shop_name` | 商户名称 | 店名／品牌名 |
| 6 | `ship_from` | 发货地址 | 当当 `#shop-geo-name`；淘宝 `deliveryVO.deliveryFromAddr` |
| 7 | `shop_star` | 商户星级 | 当当 `score-service.shopScore` 数值分；淘宝 `storeCardVO.overallScore` |
| 8 | `sku_review_count` | SKU评论数 | 淘宝按 `skuId` 本地聚合派生，其余 `NA` |
| 9 | `spu_review_count` | SPU评论数 | 当当 `summary.total_comment_num`；淘宝 `data.total` |
| 10 | `price` | 商品价格 | 当当 `#dd-price`；淘宝 `priceVO.price.priceText`；唯品会 `vipShopPrice` |
| 11 | `category` | 商品类别 | 当当 `pathName` 中文名；淘宝 `categoryId`；唯品会 `cat3_<id>` |
| 12 | `sku_image_urls` | SKU图片链接 | 当当 `#largePic`；淘宝 `skuBase.props[].values[].image` |
| 13 | `spu_image_urls` | SPU图片链接 | 淘宝 `item.images`/`headImageVO`；唯品会 `goodsImage`+`squareImage`；当当按 `mainProductId` 归并派生 |
| 14 | `sku_desc` | SKU描述文本 | 当当 `#detail_describe`/`productSubName`；淘宝 `skuBase` 规格名 |
| 15 | `spu_desc` | SPU描述文本 | 当当由同 SPU 各 SKU 描述归并派生；淘宝仅 `subtitle` |
| 16 | `review_id` | 评论编号 | 当当 `data-comment-id`；淘宝 `rateList[].id`；唯品会 `reputationId` |
| 17 | `user_id` | 用户编号 | 仅本地派生：当当头像数字 token 哈希、唯品会 `userIdentity` 哈希；淘宝恒 `NA` |
| 18 | `review_date` | 日期 | `YYYY-MM-DD`，原生或由时间戳／`feedbackDate` 派生 |
| 19 | `review_text` | 正文 | 评论文本，去除换行 |
| 20 | `review_like_count` | 评论点赞数 | 当当 `data-number`；淘宝 `interactInfo.likeCount`；唯品会 `usefulCount` |
| 21 | `review_dislike_count` | 评论点踩数 | 三平台均 `NA` |
| 22 | `review_time` | 评论时间 | 当当精确到秒；淘宝展示级（`11月8日`）；唯品会毫秒时间戳 ISO |
| 23 | `truth_label` | 商品真假标签 | 三平台均 `NA`，需按项目口径人工／规则标注 |
| 24 | `extra_json` | 平台独有字段 | JSON 字符串，见第 5 节 |

### 20 个业务字段的可得性矩阵

`✅` 平台原生可取；`🔧` 本地派生；`🔑` 需额外登录态请求；`❌` 不可得。

| 字段 | 当当 | 淘宝 | 唯品会 |
| --- | --- | --- | --- |
| 商户编号 | ✅ | ✅ | ✅ |
| 商户名称 | ✅ | ✅ | ✅ |
| 发货地址 | ✅（自营商品无） | ✅ | ❌ |
| 商户星级 | ✅（自营商品无） | ✅ | ❌ |
| SKU评论数 | ❌ | 🔧 | ❌ |
| SPU评论数 | ✅ | ✅ | ❌ |
| 商品价格 | ✅ | ✅ | ✅ |
| 商品类别 | ✅（ID＋中文名） | ✅（仅 ID） | ✅（仅 cat3 ID） |
| SKU图片链接 | ✅ | ✅ | ❌ |
| SPU图片链接 | 🔧 | ✅ | ✅ |
| SKU描述文本 | ✅ | ✅（规格名） | ❌ |
| SPU描述文本 | 🔧 | 🔑 | ❌ |
| 评论编号 | ✅ | ✅ | ✅ |
| 用户编号 | 🔧 | ❌ | 🔧 |
| 日期 | 🔧 | ✅ | 🔧 |
| 正文 | ✅ | ✅ | ✅ |
| 评论点赞数 | ✅ | ✅（稀疏，约 8.3% 非零） | ✅ |
| 评论点踩数 | ❌ | ❌ | ❌ |
| 评论时间 | ✅（精确到秒） | ✅（展示级） | ✅（毫秒） |
| 商品真假标签 | ❌ | ❌ | ❌ |

**三平台都能原生爬到 8 个**：商户编号、商户名称、商品价格、商品类别、评论编号、正文、评论点赞数、评论时间。
**两家能爬（唯品会缺）**：发货地址、商户星级、SPU评论数、SKU图片链接、SKU描述文本（当当＋淘宝）；SPU图片链接（淘宝＋唯品会原生、当当派生）。
**单平台独有**：SKU评论数与标准日期字段仅淘宝可得（前者为派生）。

---

## 4. 缺失字段及原因（逐条）

| 字段 | 平台 | 原因 |
| --- | --- | --- |
| 发货地址、商户星级 | 唯品会 | 公开评论接口 `reputationProduct` 只有品牌与类目字段，不返回店铺地理与评分；TFS 详情接口返回 `Forbidden by TFS (11000)`，故无补充来源 |
| 发货地址、商户星级 | 当当（自营商品） | 自营页无 `#shop-geo-name`，`score-service` 对 `shopId=0` 返回空 `shopScore`；第三方店铺才有 |
| SKU评论数 | 全部 | 当当评论按 `mainProductId`（SPU）聚合，传 SKU 或置空都返回同一 `total_comment_num`，无 per-SKU 计数；淘宝接口只有 SPU 级 `total`，虽每条评论带 `skuId` 可派生但非原生；唯品会按 `spuId` 取评论 |
| SPU评论数 | 唯品会 | `queryBySpuId_for_pc` 的 `data` 是评论列表，无 `total`/计数键 |
| SKU图片、SKU描述 | 唯品会 | 接口不区分 SKU/SPU 两级，`goodsImage`/`squareImage` 为 SPU 主图；`product_desc` 在 100 条试采中填充 0/100 |
| SPU描述正文 | 淘宝 | 本轮只取得 `title`/`subtitle`/`skuText` 与 `descUrl` 线索，详情长描述需登录态下额外请求描述页，未实测到正文，故判 `login` |
| 用户编号 | 淘宝 | `rateList[].userId` 60 条实测恒为 `'0'`，`userNick` 为掩码（如 `l**5`）；`mtop.user.getusersimple` 返回的是登录者自身编号，不是评论者 |
| 用户编号 | 当当／唯品会 | 平台只暴露昵称与头像数字 token，派生哈希**不等于注册账号**，且当当匿名用户大量存在、未验证全局唯一性 |
| 日期 | 当当／唯品会 | 无独立日期字段，由 `2018-10-04 12:34:43` 截前 10 位 / `postTime` 毫秒戳本地算出 |
| 评论点踩数 | 全部 | 当当 `.cai` 踩控件在评论详情页被 HTML 注释掉、`comment/list` 无踩计数；淘宝 `interactInfo` 只有 `alreadyDislike`/`dislikeReasons`，无数值；唯品会无该键 |
| 商品真假标签 | 全部 | 平台均无原生真伪二分类。仅有弱线索：当当 `<li class='zpbz'>正品保障</li>`、淘宝「假一赔四」保障文案与 `aiPhotoTagText`「疑似使用 AI 技术生成，请谨慎甄别」、淘宝 `dislikeReasons` 含「疑似AI图」。这些是服务承诺／评图提示，**不是标签**，可用来生成弱监督线索 |

**重要提示**：`truth_label` 全为空，项目的标签口径（虚假=1、真实=0、90% 不确定=2、30~40% 虚假=3）必须靠后续人工标注或规则初筛补上；公开数据集只能用于格式参考与训练对照，不得用于补齐爬取数据。

---

## 5. `extra_json` 中的平台独有字段

统一字段之外的信息不丢弃，序列化进 `extra_json`（缺失值同为 `NA`）：

| 平台 | 独有字段 |
| --- | --- |
| 当当 | `spu_id`, `category_path`, `original_price`, `dd_shop_id`, `sup_id`, `user_name`, `reply_count`, `comment_score`（10 分制）, `good_rate`, `average_score`, `page_count`, `service_badge`（正品保障）, `detail_url` |
| 淘宝 | `item_id`, `sku_id`, `sku_map`, `sku_value_str`, `user_nick_masked`, `credit_level`, `rate_type`, `merchant_reply`, `review_image_urls`, `appended_feed`, `read_count`, `comment_count`, `ai_photo_tag`, `shop_url`, `seller_id`, `total_page` |
| 唯品会 | `product_title`, `original_price`, `review_rating`（五档满意度，99/100 填充）, `user_level`（如 `D3/E4`）, `user_credit`, `review_lang`, `spu_id`, `satisfied_status` |

其中**淘宝的 `ai_photo_tag`（疑似 AI 生成评图）**与**唯品会的 `review_rating`／`user_level`**对判假与账号行为分析最有价值，是三平台中独有的信息维度。

---

## 6. 使用方法

### 依赖

```bash
pip install -r requirements.txt     # 仅 requests
python --version                    # 建议 Python 3.9+
```

脚本不依赖 Playwright／浏览器（登录态 JSON 由你另行导出），国内直连即可；`PROXIES` 默认为 `{"http": None, "https": None}`。

### 当当（无需登录）

```bash
python dangdang_crawler.py --pids 25340451,27898728 --pages 3 --limit 100
python dangdang_crawler.py --category 4008154 --pids-from-category --pages 2 --out dd.csv
```

### 唯品会（无需登录）

```bash
python vip_crawler.py --limit 100 --keyword 连衣裙
python vip_crawler.py --state /path/to/login_live_state.json --limit 200 --out vip.csv
```

### 淘宝（需登录态）

```bash
python taobao_crawler.py --state /path/to/login_live_state.json \
    --items 891644124146 --pages 3 --out taobao_reviews.csv

# 用开源建议的保守配额 20s/页（3 页/60 秒）
python taobao_crawler.py --state ... --items 891644124146,666640816810 --conservative

# 可选：额外请求商详接口以填充商户／SKU／价格字段（data 结构由页面生成）
python taobao_crawler.py --state ... --detail-data '{"id":"891644124146"}'
```

也可绕过文件直接给 token：`--tk <_m_h5_tk值> --cookie '<完整 Cookie 头>'`。

### 主要参数

| 参数 | 脚本 | 默认 | 说明 |
| --- | --- | --- | --- |
| `--pids` | 当当 | `25340451,27898728` | 逗号分隔商品 ID |
| `--category` / `--pids-from-category` | 当当 | 空 / 关 | 从 `cid{cid}.html` 分类页抓取商品 ID |
| `--keyword` | 唯品会 | `连衣裙` | 搜索接口关键词 |
| `--state` | 淘宝／唯品会 | 空 | Playwright `storage_state` JSON 路径 |
| `--items` | 淘宝 | `891644124146` | 逗号分隔 `itemId` |
| `--pages` / `--pages-per-spu` | 全部 | 3 / 5 | 每个商品最多翻页数 |
| `--limit` | 全部 | 100 | 总条数上限 |
| `--sleep` | 全部 | 见下表 | 请求间隔；**低于安全下限会被拒绝执行** |
| `--conservative` | 淘宝 | 关 | 强制 20s/页 |
| `--out` | 全部 | `<平台>_reviews.csv` | 输出 CSV 路径，同时生成同名 `.jsonl` 与 `_stats.json` |

### 输出示例

`*_stats.json` 含 `collected`、`requests`、`per_pid`/`per_item`、`empty_pages` 与 `field_fill`（逐列非 `NA` 计数），可直接用来算缺失率并合并三平台结果。

---

## 7. 安全速率（严禁提速）

| 平台 | 固定间隔 | 每次返回 | 实测安全周期 | 单人 2 万条线性外推 |
| --- | --- | --- | --- | --- |
| 当当 | 1.5s | 10 条 | 1.5 + 0.350 = **1.85s/请求** | 约 1.03 小时 |
| 唯品会 | 1.2s | 20 条 | 1.2s/请求 | 约 0.42 小时 |
| 淘宝 | 6.0s（验证轮用过 4.5/5/6s，取最保守） | 20 条 | 实测约 5.29s/页 | 约 1.47 小时；保守 20s/页 为 5.56 小时 |

上述为**纯被动观测**的线性外推，不代表可通过提速压缩；六人并行需各自独立账号且各自维持同等安全速率。脚本内建保护：

- `--sleep` 低于实测下限直接 `sys.exit(2)` 拒绝执行；
- 单线程顺序，无并发、无代理池、无重试刷接口；
- 当当遇 `aliyun_waf`／滑动验证、唯品会遇 `Forbidden by TFS`、淘宝遇 `RGV587`／`FAIL_SYS_USER_VALIDATE`／`x5sec`，**立即停止并打印原因**，不做任何绕过；
- 淘宝 `FAIL_SYS_TOKEN_EMPTY` 时按验证轮观测到的机制刷新一次 token 并重试一次（不增加频率）。

---

## 8. 已知限制与数据质量提醒

1. **当当的 WAF 是边缘层风控，登录无法解决**：验证轮同 IP 匿名连续约 66 请求正常，之后同一匿名首次请求即触发阿里云 WAF JS 挑战／滑动验证，且商品页与 API 一起被拦；`curl_cffi` 的 Chrome124 TLS 指纹同样被拦。要保证零中断需换干净出口 IP 或将该平台视为条件源。
2. **淘宝 token 会过期**，过期后需重新在浏览器登录并导出 `storage_state`；PC 详情页评价 DOM 被 x5sec 单独拦截，但本仓库走的是签名接口路径，不受影响。
3. **淘宝评论展示上限** 900/5000 类口径，2 万条必须跨多个商品；约 46% 为「该用户觉得商品非常好」类模板好评，需清洗；`likeCount` 稀疏。
4. **唯品会评价严重偏斜**：100 条试采中 98 条为五星，需用 `keyWordNlp` 或 `satisfiedStatus` 分层采集中差评，否则真实／虚假标签分布不可用。
5. **SKU/SPU 两级并非三平台都区分**：当当评论按 SPU 聚合、唯品会按 `spuId`，仅淘宝能明确区分两级主键。
6. **训练／测试切分**需按 `product_id` 与 `shop_id` 分组（GroupKFold），避免同一商品图或同一店铺跨集造成图级／店铺级泄露。

---

## 9. 验证轮证据摘要

| 平台 | 20 字段判定 | 实采规模 | 阻塞点 |
| --- | --- | --- | --- |
| 当当 | `ok 13 / derived 4 / absent 3` | 3 商品约 50 条评论、约 66 请求 | 部分旧接口 404／WAF `IvdCfg1`；SKU 级评论数不提供 |
| 唯品会 | 原 30 列中 19 列 100% 填充，`review_rating` 99/100 | 100 条唯一评论 / 2 商品 / 8 请求 | TFS 详情接口 11000（已改用公开 JSONP 绕开**链路**，非绕过风控） |
| 淘宝 | `ok 15 / derived 1 / login 1 / absent 3` | 3 页 60 条评论、15 次签名调用 | PC 评价 DOM 的 x5sec；`userId` 恒 0；点踩数不公开 |

京东（评论接口 601/444/403）与抖音电商（`pack/h5` 恒 0B、「检测到当前环境存在安全风险」）在验证轮均为 0 条评论，因此未纳入本仓库。
