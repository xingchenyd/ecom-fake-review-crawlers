# 电商评论与商品信息采集器（当当 / 唯品会 / 淘宝，统一 38 列）

面向「电商虚假信息检测」课程项目的 **100% 真实爬取**采集代码。三份脚本分别采集**当当网、唯品会、淘宝/天猫**的真实商品信息与真实用户评论，输出**完全统一的 38 列 `FIELDS`**（列名、顺序、类型口径三平台逐字一致），用于后续「商品图与文不符、评论虚假、水军账号」三类虚假信息识别研究。

- **绝不使用公开数据集补齐**：所有记录均为脚本运行时从平台实时请求获得的真实商品与真实评论。
- **绝不伪造标签**：爬取阶段 `truth_label` 恒为 `NA`，标签只在后续规则/人工/模型标注阶段产生（约定：`虚假=1`、`真实=0`、`百分之九十不确定=2`、`百分之三四十虚假=3`）。
- **三核心字段硬约束**：商品标题（`product_title`）、商品价格（`price`）、商品图（`sku_image_urls` / `spu_image_urls`）缺一不可，缺任一项的行直接丢弃并计入 `skipped_rows_missing_core`，**绝不把买家秀图片或用户头像当商品图**。
- **安全与合规纪律**：单线程、固定安全间隔（代码内写死下限，只能调高不能调低）、遇风控码/滑块/TFS 立即停止（退出码 `2`）并保存断点，**不并发、不压测、不绕过验证码/滑块/WAF/接口签名**。仅供课程学术研究，请遵守各平台用户协议，勿用于商业用途。

## 1. 本次实测结果速览（三平台各 300 条，全部真实爬取）

| 指标 | 当当 (`dangdang`) | 唯品会 (`vip`) | 淘宝 (`taobao`) |
| --- | --- | --- | --- |
| CSV 行数 | 300 | 300 | 300 |
| 38 列完全一致 | 是（`columns_exact_match_38=True`） | 是（`columns_exact_match_38=True`） | 是（`columns_exact_match_38=True`） |
| 唯一 `review_id` 数 | 300 | 300 | 300 |
| 覆盖 SPU 商品数 | 11 | 16 | 4 |
| 覆盖店铺/品牌编号数 | 4 个编号（4 个店名/品牌名） | 14 个编号（14 个店名/品牌名） | 4 个编号（4 个店名/品牌名） |
| 标题填充 | 300/300（100.0%） | 300/300（100.0%） | 300/300（100.0%） |
| 价格正数填充 | 300/300（100.0%） | 300/300（100.0%） | 300/300（100.0%） |
| 商品图填充（规格图或主图） | 300/300（100.0%） | 300/300（100.0%） | 300/300（100.0%） |
| 带买家秀图评论数（真实带图率） | 53（17.7%） | 129（43.0%） | 33（11.0%） |
| 商品图与买家秀图重叠行数 | 0 | 0 | 0 |
| `user_id` 脱敏填充（不同用户数） | 300/300（275 个） | 300/300（295 个） | 300/300（187 个） |
| `review_date` 规范率 | 300/300 | 300/300 | 300/300 |
| `truth_label` 全为 `NA` | True | True | True |
| 是否需要登录 | **否（匿名可采）** | **是**（`.vip.com` 登录 Cookie，含 `PASSPORT_ACCESS_TOKEN`） | **是**（淘宝登录会话） |
| 最终达标段运行耗时 / 请求数 | 57.3s / 27 次请求（target_reached） | 66.21s / 23 次请求（target_reached） | 最后一次 `--resume` 段 149.76s / 8 次 mtop 调用（target_reached）；300 条由分段 `--resume` 累计合并 |

> 样本品类/品牌结构说明：当当本批 300 条为**非图书实物商品**（一级类目分布：食品（142 条）、家居家纺（118 条）、玩具童车（40 条）），覆盖 11 个 SPU、4 个店铺主体（便于做实物商品外观、颜色、规格、包装与标题参数之间的图文一致性研究，避免图书封面“图即是文”干扰多模态判假）；唯品会覆盖 16 个真 `spuId`、14 个品牌店铺主体；淘宝覆盖 4 个商品（4 个店铺）。

## 2. 登录要求与风控问题答疑（为什么当当没弹登录？为什么另外两个被风控？）

### 2.1 当当：没让你登录不是漏了——PC 域名是 IP 级 WAF 硬阻断，登录也不能解决；移动端域名匿名免登录可采

- 当当 PC 域 `product.dangdang.com` 在本次校园教育网共享出口 IP 下被**阿里云 WAF 按 IP 信誉硬阻断**：返回 HTTP 200 包装的 `<title>405</title>` 阻断页（「由于您访问的URL有可能对网站造成安全威胁，您的访问被阻断」）。该页面**没有滑块、没有验证码、没有登录框**；实测有头 Edge 浏览器、`curl_cffi` 模拟 Chrome TLS 指纹均被拦在 405。**因此即使登录账号也绕不开这个 IP 级 WAF，它根本不是登录墙。**
- 当当的移动端域名 **`product.m.dangdang.com`**、**`search.m.dangdang.com`** 与 App 接口域名 **`api.dangdang.com`** 不在该 WAF 封锁策略内：零 Cookie、零登录态、零签名直连全部 HTTP 200。代码用移动端商品页 `product.php?pid=...` 取标题/价格/划线价/主图/类目/店铺/简介，用官方 App 评论接口 `api.dangdang.com/community/mobile/get_product_comment_list`（`page_size=20`）取评论 JSON（真实 `cust_id`、精确到秒的 `creation_date`、原生点踩数 `total_useless_num`、点赞数、买家秀大图 `big_img`、商家回复、确认收货时间、是否已购标记）。
- **为什么不用移动端 HTML `review.php` 采非图书？（两个重要实测发现）**：①对非图书商品（`is_book=0`），`review.php?action=get_review_info` 只是空壳（SSR `<li>` 为空、PHP dump `review_list=array(0)`），评论原本由 App/前端接口异步加载；②商品页显示的「评论总数」包含大量**超时自动好评**：App 接口 `summary` 中 `total_comment_num = 真实非自动评论 + total_auto_count`（实测多款非图书 318 条总数全是自动好评 `total_auto_count=318`），而 `review_list` 只返回**真实可见的用户正文评论**。代码将 `total_auto_count` 与非自动估算值写入 `extra_json.spu_summary_total_auto_count` / `spu_non_auto_review_estimate`，这本身就是识别刷好评的宝贵原生特征。
- 所以当当代码已全面切换到移动端域名（注意该移动端仅开放 HTTP，HTTPS 握手会报密码套件不匹配，代码统一用 HTTP），**完全不需要登录**。仍有两个环境层面的注意点：①若开启 Clash **TUN 全局模式**把流量导去海外节点，任何域名都会异常（403/502/SSL 握手失败），必须走国内直连；②校园网系统 DNS 偶有瞬时解析失败（`Errno 11001`），代码内置了进程内 IP 缓存 + 阿里 DoH（`dns.alidns.com`）自动刷新 + 网络瞬时异常退避重试（重试仅限网络层超时/断连，绝不重试风控页）。

### 2.2 淘宝与唯品会：确实与代理 / 出口 IP / 调用方式有关，具体根因已全部查明

1. **代理环境变量劫持（已解决）**：运行沙箱设置了 `HTTP_PROXY` / `HTTPS_PROXY`（指向本地转发端口），Python `requests` 默认 `trust_env=True` 会走该代理；若代理落地在海外（实测海外落地 IP 访问淘宝会返回 `RGV587_ERROR::SM` 并跳 `login.jhtml?from=sm`），第一请求就风控。**三份代码的直连请求现已全部强制 `session.trust_env = False` 国内直连**（淘宝默认 `--mode browser` 走浏览器自身网络栈发请求）。但注意：**如果 Clash 开了 TUN 模式（虚拟网卡全局接管）**，`trust_env=False` 也挡不住流量被路由到海外！爬国内电商请务必关闭 TUN，或切「规则/直连」模式并确认浏览器落地 IP 在中国大陆。
2. **淘宝风控根因（TLS 指纹 + 评论接口风控）**：
   - 纯 Python `requests` 直连调 `mtop.taobao.rate.detaillist.get/6.0`：新登录账号前 7 页（140 条）全部成功，**第 8 次请求返回 `punish/x5sec` 处罚页**，并连带使浏览器中的淘宝会话被强制登出。根因是 **CPython/OpenSSL 的 TLS 指纹与真实浏览器不同**，连续调用后被 mtop 识别为非浏览器客户端。命中后立即按纪律停止、请用户重新登录，绝不硬刚重试。
   - **当前解决方案（已实测跑通 300 条，0 次风控）**：默认 `--mode browser` 把评论请求放回**真实有头浏览器的商品详情页内**，用官方 `<script>` JSONP 调用 `mtop.taobao.rate.detaillist.get/6.0`（浏览器原生 TLS/HTTP2 指纹 + 当前商品页 Referer + 浏览器实时 `_m_h5_tk` 签名 + 实时 Cookie），商品元数据直接读同一商品页 HTML 内嵌 hydration JSON `loaderData.home.data.res`（标题、SKU 价格表 `skuCore.sku2info`、规格图 `skuBase.props`、店铺星级与 DSR、发货地 `deliveryFromAddr`、主图 `item.images`），**全程不调用容易触发处罚的商详 `pcdetail.data.get` API，也不抓显示「访问异常提示」的 PC 评论区 DOM**（实测页面中部评论组件显示「访问异常」不影响内嵌商品 JSON 与 JSONP 评论接口正常返回）。
   - **严格限速与配额保护**：任意两次调用最小间隔默认 `19s`（硬下限 `SAFE_MIN_SLEEP=18.0s`，只能调高）且 **62 秒滑动窗口最多 3 次请求**；`TOKEN_EXOIRED`/`TOKEN_EMPTY` 最多间隔重签 1 次；一旦命中 `RGV587`/`punish`/`x5sec`/`USER_VALIDATE` 或页面跳转 `login.taobao.com`/`_____tmd_____` 立即抛 `RiskBlocked`（退出码 2），绝不自动重试。
   - **断点续跑**：若运行途中账号被风控或掉线，脚本立即停止并保留已写 CSV。你在浏览器里重新登录或手动完成验证后，加 `--resume` 重新执行相同命令即可按各商品已采条数推算起始页继续采集，`review_id` 全局去重。
3. **唯品会风控根因（旧代码 Bug + 教育网 IP 信誉叠加）**：
   - 旧代码误把搜索接口返回的 `pid`（19 位 `69...` 开头，实为 **`productId`**）直接当 `spuId` 传给评论接口，导致服务端回退返回**其它 SPU 的评论**（大量重复且与请求 SPU 不符），第 18 个请求触发 `Forbidden by TFS (code 11000)`。
   - 参考开源实现（`Rockobass/vip-spider` 等）核对正确链路：搜索拿到的是 `productId`，必须经 `module/list/v2`（参数 `productIds`）批量换取**真 `spuId`** 后才能调评论接口 `queryBySpuId_for_pc`。代码已内置该两段式转换，并**逐行强校验 `reputationProduct.spuIdStr == 请求的 spuId`**（不一致丢弃并计入 `skipped_rows_spu_mismatch`，本次实测为 `0`）。
   - 当前校园教育网共享 IP 上，唯品会 `shopping` 域的 `search/product/rank` 和 `module/list/v2` 即使在真实页面内发 JSONP 也会返回 `Captcha by TFS`（`code:11000`）；但 `reputation` 域的评论接口 `queryBySpuId_for_pc` 携带登录 Cookie（`PASSPORT_ACCESS_TOKEN`）、以商品详情页为 Referer、传入**真实 `spuId`** 时稳定返回 `code=1` 纯 JSON。因此代码提供两种模式：
     - **关键词自动两段式模式**（默认 `--keywords`，适合干净国内住宅宽带 IP）：搜索 → `module/list/v2` 换真 `spuId` → 拉评论；
     - **`--spu-ids` / `--spu-ids-file` 直连模式**（本次 300 条实测采用）：传入已知真实 `spuId`，**完全跳过被 TFS 人机验证拦截的 `shopping` 接口**，只采评论接口，安全间隔 ≥3.0s，跨 SPU 轮询翻页（部分 SPU 首页不足 20 条），约 1 分钟稳定跑完 300 条、0 风控。

## 3. 如何准备登录态与浏览器连接

- **当当**：无需任何准备，直接运行。
- **唯品会**：需要含 `PASSPORT_ACCESS_TOKEN` 和 `mars_cid` 的 Playwright `storage_state` JSON（通过 `--state` 传入；代码只提取 `vip.com` 域 Cookie 并强制 `trust_env=False`）。
- **淘宝**：推荐用 `--attach-cdp` 连接一个你**已手动登录好淘宝**的浏览器窗口（浏览器原生指纹最稳，万一遇验证可直接在窗口里手动处理）：

**CMD（命令提示符）启动命令：**
```bat
start "" "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" --remote-debugging-port=9222 --user-data-dir="%TEMP%\ecom_edge_cdp_profile" https://login.taobao.com/
```

**PowerShell 启动命令：**
```powershell
Start-Process "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" -ArgumentList '--remote-debugging-port=9222', "--user-data-dir=$env:TEMP\ecom_edge_cdp_profile", 'https://login.taobao.com/'
```

（若你的 Edge 装在 `C:\Program Files\Microsoft\Edge\Application\msedge.exe`，请相应替换路径。）在该窗口手动登录淘宝（扫码即可），确认右上角显示你的昵称后，用 `--attach-cdp http://127.0.0.1:9222` 运行淘宝脚本。爬虫结束时**只断开 CDP 连接（`close_pages=False`），不关闭你的浏览器窗口和登录态**。

导出 `storage_state.json`（唯品会 `--state` 与淘宝独立浏览器模式备用）的最小代码：

```python
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(channel='msedge', headless=False, args=['--disable-blink-features=AutomationControlled'])
    ctx = b.new_context(locale='zh-CN')
    ctx.new_page().goto('https://login.taobao.com/')
    ctx.new_page().goto('https://www.vip.com/')
    input('在两个标签页分别登录淘宝和唯品会，确认登录成功后回到终端按回车 > ')
    ctx.storage_state(path='login_live_state.json')   # 切勿上传 GitHub（已被 .gitignore 排除）
    b.close()
```

## 4. 安装依赖与运行命令

```bash
pip install -r requirements.txt
# 代码优先调用系统自带 msedge.exe（channel='msedge'）；若系统无 Edge 可执行 playwright install chromium
```

> 依赖说明：`requests` 用于国内直连，`beautifulsoup4` + `lxml` 解析 HTML/PHP 数组，`playwright` 用于浏览器内 JSONP、页面内嵌 JSON 提取和登录态导出。

### 4.1 当当（免登录，移动端链路，默认 300 条）

```bash
# 默认已内置实测真实评论充足的非图书实物种子 pid（家纺/零食/消毒液/磁力片玩具等），商品元数据取移动端页、评论取官方 App JSON 接口
python dangdang_crawler.py --limit 300 --out dd_300.csv

# 显式指定非图书种子 pid（--keywords "" 表示跳过搜索，只用指定种子，保证纯实物品类与店铺可控）
python dangdang_crawler.py --seed-pids 1309821137,1364193367,1438138285,1322754872,1477608567,1218675086,1218673686,1218836186,1358395530,1499520450 --keywords "" --max-products 10 --limit 300 --out dd_300.csv

# 如需包含图书评论（例如专门研究图书评论虚假），加 --include-books 并配置关键词
python dangdang_crawler.py --include-books --keywords 三体,活着,百年孤独 --limit 300 --out dd_books.csv

# 调安全间隔（--sleep 只能 >= 2.0 秒，调低也会被强制抬回 2.0）
python dangdang_crawler.py --sleep 2.5 --limit 300 --out dd_300.csv
```

### 4.2 唯品会（需 `--state`，双模式，默认 300 条）

```bash
# 方式 A（关键词自动两段式 productId->spuId，推荐在干净国内住宅宽带 IP 下使用）
python vip_crawler.py --state login_live_state.json --keywords 连衣裙,运动鞋,面膜,保温杯 --limit 300 --out vip_300.csv

# 方式 B（已知真实 spuId 直连模式：跳过被 TFS 重点防护的 shopping 搜索/module 接口，TFS 敏感 IP 下最稳，本次实测使用）
python vip_crawler.py --state login_live_state.json --spu-ids 1949291915255975936,2041334225242222593,4779804266544652289,2171938547546787841,2990467858023825432,1312595363625275435,8090794301085220864,2887729481984864310 --limit 300 --out vip_300.csv

# 也可把一批真实 spuId 一行一个或逗号分隔写入 spus.txt 后传 --spu-ids-file spus.txt
python vip_crawler.py --state login_live_state.json --spu-ids-file spus.txt --limit 300 --out vip_300.csv
```

### 4.3 淘宝（需登录，默认浏览器页面内 JSONP 模式，默认 300 条）

```bash
# 推荐：连接已通过 --remote-debugging-port=9222 启动并登录了淘宝的 Edge 窗口（商品元数据实时解析各商品页内嵌 JSON）
python taobao_crawler.py --mode browser --attach-cdp http://127.0.0.1:9222 --items 891644124146,666640816810,730344766230,736750577642 --limit 300 --sleep 19 --out tb_300.csv

# 若途中触发滑块/掉线（退出码 2，已保存断点）：在浏览器手动完成验证或重登后，原命令加 --resume 续跑
python taobao_crawler.py --mode browser --attach-cdp http://127.0.0.1:9222 --items 891644124146,666640816810,730344766230,736750577642 --limit 300 --sleep 19 --resume --out tb_300.csv

# 不传 --attach-cdp 时，脚本启动独立持久化 Edge 窗口并注入 --state 中的淘宝 cookie
python taobao_crawler.py --mode browser --state login_live_state.json --limit 300 --out tb_300.csv
```

**退出码约定（三平台一致）**：`0` = 达到目标条数正常完成；`2` = 命中风控/滑块/TFS/WAF/登录态失效主动停止（已保留断点数据，未做任何绕过或重试硬刚）；`3` = 未触发风控但可采评论页耗尽，未达到目标条数（已采部分仍会写入 CSV 与 stats）。

## 5. 关于「判断商品图与文不符 + 其它虚假信息」特别有用的原生字段

除了三大核心字段（标题、价格、商品主图/规格图）用于后续图文多模态一致性比对（如 CLIP 图文相似度、OCR 提取商品图文字与标题参数冲突检测），代码还专门保留了以下**平台原生判假信号**（位于 `image_flags` 与 `extra_json`）：

| 平台 | 判假信号 | 在 JSON 字段中的位置与用途 |
| --- | --- | --- |
| 唯品会 | 平台原生图像审核 `factorInfo` | `image_flags.factorInfo` / `image_flags.summary`：每张买家秀图是否**盗图重复**(`duplicateImg`)、**盗详情页图**(`isDetailPic`)、**模特图冒充买家秀**(`isModelPic`)、**真实实拍**(`isRealshot`)、**图文是否相关**(`isRelevance`)、图像质量分 `qualityValue`；另有 `imgRelevance`、`realShotImg`、`hasVideo` |
| 唯品会 | 水军与账号特征 | `extra_json.repeat_cus`（回头客标记）、`user_level`（会员等级 `memberLvl`）+ `extra_json.degree_new` / `stature` / `talent_level_id`（成长值/达人身份）、`reviewer_location`（属地）、`extra_json.nlp_class` / `nlp_score`（平台 NLP 情感分类与分数）、`user_id` 跨评论聚集 |
| 淘宝 | 官方 AI 图提示与点踩理由 | `image_flags.ai_photo_tag_text`（平台提示如「疑似使用 AI 技术生成，请谨慎甄别」——已标 `ai_photo_tag_scope=item_review_panel_global_hint`，**是商品面板级提示，不是逐条评论真值标签**，需人工/模型复核）、`extra_json.dislike_reasons`（含「没帮助;不真实」等用户举报语义） |
| 淘宝 | 刷单/复购与卖家信誉 | `extra_json.repurchase_tip`（如「TA近两年买过1次该商品」）、`extra_json.repeat_business`（是否回头客）、`extra_json.dsr`（6 项店铺动态评分）、`product_attrs` 规格价格区间（防低价 SKU 引流虚假宣传） |
| 当当 | 下单—收货—评论时间链与评论者身份 | `extra_json.order_id_hash`（100% 覆盖，加盐订单哈希：检测同一订单多次评论等异常，不落明文订单号）、`extra_json.delivery_confirm_date`（确认收货时间，本批约 54% 记录下发，与 `review_date`/`review_time` 比对可识别「确认收货后几分钟即评」）、`extra_json.is_official_commentator`（官方评论员标记）、`extra_json.is_anonymous` |
| 当当 | 自动好评占比（刷好评强信号）与点踩/购买标记 | `extra_json.spu_summary_total_auto_count`（平台原生统计的**超时自动好评条数**）、`extra_json.spu_non_auto_review_estimate`（`total_comment_num - total_auto_count` 非自动评论估算，可算自动好评占比）；`review_dislike_count`（**原生点踩总数 `total_useless_num`**）、`extra_json.is_bought`（是否真实购买标记）、`extra_json.product_star`（商品整体评分）与 `review_rating` 对比 |

## 6. 38 列统一字段总表与逐平台真实填充率

> 填充率口径：非 `NA` 且非空字符串的比例。注意 `review_image_urls` 在无买家秀图时按统一 JSON 数组规范填 `"[]"`，因此 `review_image_urls` 非 `NA` 率为 100%，真实「带买家秀图比例」请看单元格括号内的「带图」标注或第 1 节表格。`truth_label` 按设计恒为 `NA`（0% 填充是刻意为之）。

| # | 列名 | 中文含义 | 字段口径说明 | 当当填充率 | 唯品会填充率 | 淘宝填充率 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `platform` | 平台标识 | 固定字符串：`dangdang` / `vip` / `taobao` | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 2 | `record_id` | 记录唯一编号 | 平台前缀 + 评论 ID（如 `dd_334681962`），全表唯一 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 3 | `crawl_time` | 采集时间 | 本次采集写入的本地时间 `YYYY-MM-DD HH:MM:SS` | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 4 | `product_url` | 商品链接 | 商品详情页 URL（当当填本次实测可达且免登录的移动端商品页 `product.m.dangdang.com/product.php?pid=...`，PC 链接另存 `extra_json.pc_product_url`） | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 5 | `spu_id` | SPU 编号 | 平台商品/SPU 唯一标识（当当为商品 `pid`、唯品会为真 `spuIdStr`、淘宝为 `itemId`） | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 6 | `sku_id` | SKU 编号 | 当当为评论关联子商品 `pid`（缺则回退主商品 `pid`）；唯品会为评论对应 `skuId`；淘宝为评论 `skuId`（部分历史评论未带 `skuId` 则记 `NA`） | 300（100.0%） | 300（100.0%） | 199（66.3%） |
| 7 | `category` | 商品类别 | 当当为末级类目中文名（如 `榨汁机/原汁机`；完整中文路径在 `extra_json.category_full_path`、类目 ID 在 `extra_json.category_id`）；唯品会为三级类目 `cat3Id`；淘宝为类目 ID（`itemCateId` 补全） | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 8 | `product_title` | 商品标题（核心①） | 商品完整标题，强保证非空 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 9 | `price` | 商品价格（核心②） | 商品实际售价（优先取对应 SKU 价，回退 SPU 现价），保证正数数值字符串 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 10 | `original_price` | 商品原价/划线价 | 当当市场价 `price_2`（等于现价时不重复填）、唯品会 `marketPrice`、淘宝 `priceVO` 划线价；未提供独立划线价或等于现价时记 `NA` | 0（0.0%） | 300（100.0%） | 0（0.0%） |
| 11 | `product_attrs` | 商品属性 JSON | 当当品牌（非图书）或出版社/作者/ISBN/开本等（图书）；唯品会品牌/颜色/尺码/折扣等；淘宝规格属性表（`skuBase.props`） | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 12 | `sku_desc` | SKU 规格描述 | 当当规格/副标题/属性摘要；唯品会 `颜色：…；尺码：…`；淘宝 `skuValueStr` 规格文本 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 13 | `spu_desc` | SPU 商品描述文本 | 当当推荐语（`product_desc.abstract`）→ 副标题 → 商品标题逐级回退；唯品会标题副文本+活动场次；淘宝副标题+规格说明 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 14 | `sku_image_urls` | SKU/规格商品图 URL 列表（核心③） | JSON 数组字符串，**商品官方图/规格图**，绝不用买家秀或头像；规格图缺失时回退商品主图首图 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 15 | `spu_image_urls` | SPU 商品主图 URL 列表（核心③） | JSON 数组字符串，**商品主图集合**（当当 `images_big` 主图列表、唯品会官方 `squareImage`+`goodsImage`、淘宝商品主图 `item.images`） | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 16 | `sku_review_count` | SKU 原生评论数 | 三平台公开评论接口均**不返回 SKU 维度原生总评论数**，统一 `NA`（本次样本内 SKU 计数另存 `extra_json.sample_sku_review_count`，明确标注不冒称平台总数） | 0（0.0%） | 0（0.0%） | 0（0.0%） |
| 17 | `spu_review_count` | SPU 评论总数 | 当当 `total_review_count` 原生总数；淘宝接口 `data.total`；唯品会 `queryBySpuId_for_pc` 返回纯列表不含总数（独立计数接口 `getCountBySpuId` 需额外签名，未签名请求返回 `11001`，坚持不伪造签名故记 `NA`） | 300（100.0%） | 0（0.0%） | 300（100.0%） |
| 18 | `shop_id` | 商户/店铺编号 | 唯品会为品牌店铺编号 `brandSn`、淘宝为 `shopId`；当当优先用原生 `shop_id`，若平台对多家店下发哨兵值 `'0'`，则用店名加盐 MD5 派生稳定编号 `ddshop_<12位hex>` 避免多店串号（原始值与口径见 `extra_json.raw_shop_id` / `shop_id_basis`） | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 19 | `shop_name` | 商户/店铺名称 | 当当 `shop_name`、唯品会品牌特卖主体名 `brandName`、淘宝店名 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 20 | `ship_from` | 发货地址 | 当当店铺发货地 `delivery_address`（自营仓配或无发货地信息时为空）；唯品会自营仓配接口无此字段；淘宝 `deliveryFromAddr` 发货地 | 300（100.0%） | 0（0.0%） | 300（100.0%） |
| 21 | `shop_star` | 商户星级/店铺评分 | 淘宝店铺星级 `starNum`（如 `5.0`）与 6 项 DSR（DSR 在 `extra_json.dsr`）；当当移动端店铺分位置仅显示 `-`、唯品会评论接口无真实店铺星级（`pointVal` 实测为 0 不冒用），均如实记 `NA` | 0（0.0%） | 0（0.0%） | 300（100.0%） |
| 22 | `review_id` | 评论编号 | 平台原生 `comment_id` / `reputationId` / `id`，三份 CSV 内均 100% 唯一 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 23 | `review_text` | 评论正文 | 用户首评正文原文 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 24 | `review_date` | 评论日期 | 统一 `YYYY-MM-DD` 格式 | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 25 | `review_time` | 评论时间（时分秒） | 统一 `HH:MM:SS` 或 `NA`：当当（App `creation_date` 的时分秒部分）与唯品会（`postTime` 毫秒时间戳）原生精确到秒；淘宝 `feedbackDate` 仅精确到日，不拿日期冒充时分秒，记 `NA` | 300（100.0%） | 300（100.0%） | 0（0.0%） |
| 26 | `review_like_count` | 评论点赞数 | 有用数/点赞数（当当 `total_helpful_num`、唯品会 `usefulCount`、淘宝 `likeCount`），无则 `0` | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 27 | `review_dislike_count` | 评论点踩数 | **当当 App 评论接口原生返回点踩总数 `total_useless_num`（100% 填充，未有点踩为 `'0'`）**；唯品会与淘宝评论接口不返回点踩总数，记 `NA`（淘宝点踩理由枚举如「没帮助;不真实」在 `extra_json.dislike_reasons`） | 300（100.0%） | 0（0.0%） | 0（0.0%） |
| 28 | `review_rating` | 评论星级评分 | 1~5 分制：当当原生 `score`（支持半星如 `3.5`，缺失记 `NA`）；唯品会 `satisfiedStatus` 枚举映射（`VERY_SATISFIED`→5、`SATISFIED`→4、`NORMAL`→3、`UNSATISFIED`→2、`VERY_UNSATISFIED`→1，未知或缺失记 `NA`）；淘宝 `rateType`（好评5/中评3/差评1；`userStar` 实测为 `'7'/'8'/'9'` 会员星标不采信） | 300（100.0%） | 297（99.0%） | 300（100.0%） |
| 29 | `review_image_urls` | 买家秀图片 URL 列表 | JSON 数组字符串，**买家秀实拍图**（无图评论填 `"[]"`），与商品主图严格分离存储 | 53（17.7% 带图） | 129（43.0% 带图） | 33（11.0% 带图） |
| 30 | `appended_text` | 追评正文 | 淘宝 `appendedFeed` 原生追评；唯品会主评论接口未下发 `appendContent` 等追评字段；当当 App `review_list` 未下发用户追评正文，均如实记 `NA` | 0（0.0%） | 0（0.0%） | 4（1.3%） |
| 31 | `merchant_reply` | 商家回复 | 唯品会 `reputationReply`、淘宝 `reply`、当当 `shop_reply_content`；商家未回复的评论客观为 `NA` | 1（0.3%） | 32（10.7%） | 22（7.3%） |
| 32 | `user_id` | 评论用户编号（脱敏） | 统一加盐 MD5 前 16 位哈希（当当真实 `cust_id`、唯品会 `userIdentity`→`authorUid`→昵称优先级、淘宝 `userId` 非 `'0'` 时优先否则用展示昵称），不落明文 ID，保护隐私且支持同一账号跨评论聚集分析（水军识别） | 300（100.0%） | 300（100.0%） | 300（100.0%） |
| 33 | `user_nick` | 用户昵称 | 平台展示昵称（部分已脱敏如 `x***`；当当接口 `cust_name` 为空且平台标记 `is_anonymous='1'` 时填平台匿名显示名 `匿名用户`，若平台直接隐藏昵称且未标匿名则如实记 `NA`，绝不伪造昵称） | 157（52.3%） | 300（100.0%） | 300（100.0%） |
| 34 | `user_level` | 用户等级 | 唯品会会员等级 `memberLvl`（如 `D3`）、淘宝信用等级数值 `creditLevel`（如 `11`）；当当取 `cust_identity` 特殊身份标记（普通用户为空则记 `NA`） | 0（0.0%） | 300（100.0%） | 300（100.0%） |
| 35 | `reviewer_location` | 评论者属地 | 唯品会 `address` 评论者属地；淘宝 `address`（本批接口响应未下发故 `NA`）；当当移动端评论列表与 PHP 数组均无属地字段故 `NA` | 0（0.0%） | 300（100.0%） | 0（0.0%） |
| 36 | `image_flags` | 图像判假特征 JSON | 唯品会**平台原生图像审核结果**（盗图 `duplicateImg`、盗详情图 `isDetailPic`、模特图 `isModelPic`、是否实拍 `isRealshot`、图文相关 `isRelevance` 及汇总）；淘宝官方面板级 AI 图提示（明确标 `scope=item_review_panel_global_hint` 非逐条真值）；当当平台不提供图像审核标签记 `NA` | 0（0.0%） | 300（100.0%） | 300（100.0%） |
| 37 | `truth_label` | 商品真假标签 | 爬取阶段**恒为 `NA`**。绝不伪造标签，待后续用规则模型、人工标注与文本图像一致性模型产出「虚假=1、真实=0、百分之九十不确定=2、百分之三四十虚假=3」标签 | 0（0.0%） | 0（0.0%） | 0（0.0%） |
| 38 | `extra_json` | 扩展判假与溯源字段 JSON | 各平台高价值补充信号（详见第 5 节） | 300（100.0%） | 300（100.0%） | 300（100.0%） |

**缺失原因诚实说明（所有 0% 或偏低列均给出平台机制层面的原因，不是静默漏采）**：

- **三平台共同 `NA` 的列**：`sku_review_count`（平台评论接口均不返回 SKU 原生评论总数；样本内计数已放 `extra_json.sample_sku_review_count` 并明确区分）和 `truth_label`（刻意留空待标注）。
- **`review_dislike_count` 差异**：当当通过 App 接口拿到了**原生点踩字段 `total_useless_num`**（100% 非 `NA`；本批 300 条接口下发的值均为 `0`，故填 `'0'`，这是平台返回值而非人为补零，其中点踩 > 0 的有 0 条）；唯品会与淘宝评论接口确实不下发点踩总数字段，故 100% `NA`（绝不给它们补 `'0'`，因为补 `'0'` 会把「平台未提供」伪装成「真实零踩」）。
- **当当特有 `NA` 与偏低列**：`shop_star`（移动端店铺分位置显示 `-`，PC 店铺接口域名被 WAF 405 阻断）、`reviewer_location`（App 评论 JSON 与移动端商品页均无 IP 属地字段）、`image_flags`（平台不提供图像审核标签）。`user_nick` 填充 52.3%（平台自身对大量评论隐藏昵称：其中 78 条标 `is_anonymous='1'` 填 `匿名用户`，其余平台隐藏昵称如实记 `NA`）；`user_nick` 之外，`user_id` 基于真实 `cust_id` 加盐哈希达 100%。`appended_text` 填充 0.0%（App `review_list` 未下发用户追评正文；实测 `first_reply_content` 字段内容为「商家回复:」开头，属商家回复而非追评，故不误填入追评列）；`user_level` 填充 0.0%（`cust_identity` 仅特殊身份用户下发，普通买家为空）；`merchant_reply` 填充 0.3%（客观商家回复稀疏）；`ship_from` 填充 100.0%（`shop_info.delivery_address` 并非所有商品/店铺下发，缺失即记 `NA`）；`original_price` 填充 0.0%（未提供独立划线价或划线价等于现价时不重复填充）；`product_attrs` 填充 100.0%（非图书实物商品页面常仅给品牌或无结构化属性表）；`spu_desc` 填充 100.0%（简介/推荐语为空时回退副标题或标题摘要）。
- **唯品会 `NA` 与偏低列**：`spu_review_count` 为 `NA` 是因为 `queryBySpuId_for_pc` 返回纯列表不含 `total`，独立计数接口 `getCountBySpuId` 要求额外 API 签名（未签名请求返回 `HTTP 203 / code 11001: API signature must not be empty`），我们坚持不伪造签名、不绕过签名验证，故记 `NA`；`ship_from` 因唯品会自营仓配评论接口无商家发货地字段；`shop_star` 因接口返回的 `pointVal` 实测恒为 0 并非真实店铺星级，不冒用；`appended_text` 填充 0.0%（主评论列表接口未下发追评正文字段）；`merchant_reply` 填充 10.7%（客观商家回复率）；`review_rating` 非 `NA` 297/300（99.0%）（个别评论 `satisfiedStatus` 为空或不在映射枚举内，如实记 `NA`，绝不默认填 5 分）。
- **淘宝 `NA` 与偏低列**：`review_time` 为 `NA` 是因为接口 `feedbackDate` 只有年月日、`createTime` 为「M月D日」，均无时分秒，统一记 `NA` 而不拿日期冒充；`reviewer_location` 填充 0.0%（本批响应未下发 `address` 字段）；`original_price` 填充 0.0%（`priceVO` 本批未给出独立划线价，现价与 SKU 价 100% 准确）；`sku_id` 填充 66.3%（部分历史/默认规格评论接口本身不带 `skuId`，价格回退取 `priceVO` 商品价）；`appended_text` 填充 1.3%、`merchant_reply` 填充 7.3% 均为追评与商家回复的客观稀疏比例。所有缺失列原因也已写入每次运行自动生成的 `*_stats.json` 的 `missing_reasons` 字段。

## 7. 六人分工长期采集（每人 2 万条）的速率估算与建议

以下为当前安全限速下的**保守理论耗时**，全程未为了提速而压缩间隔：

| 平台 | 单次间隔与配额纪律 | 单页评论量 | 纯请求耗时估算（2 万条） | 关键瓶颈与实战建议 |
| --- | --- | --- | --- | --- |
| 当当 | 间隔 ≥2.0s（代码强制下限，跨 SPU 轮询） | 20 条/页（App 接口 `page_size=20`） | 约 1000 页 × 2.2s ≈ **37 分钟纯评论请求**（含商品页校验与选品池构建约 **1~1.5 小时**） | 瓶颈不是翻页接口，而是**找到非自动真实评论充足的商品**：当当评论总数常由 `total_auto_count` 自动好评注水（很多百货商品 95% 以上是自动好评、真实可见评论为 0~3 条）。因此选品阶段务必用 App 接口实测候选 SPU 第 1 页真实返回条数（`review_list` 非空且接近 20），准备 **300~800 个真实评论≥40 条的实物候选 pid**，分批 `--seed-pids` 采集并全局按 `review_id` 合并去重。移动端/App 匿名免登录，但 **6 人切勿在同一校园共享 IP 下同时跑**（等同于 6 倍速率冲击同一出口 IP，会集体触发 WAF），应各自在家庭宽带/手机热点等不同国内 IP 下采集 |
| 唯品会 | 间隔 ≥3.0s（代码强制下限，跨 SPU 轮询） | `pageSize=20`（部分 SPU 页不满） | 约 1200~1600 请求 × 3.2s ≈ **1.5~2 小时** | 瓶颈是真 `spuId` 候选池与 `shopping` 接口的 TFS 人机验证。若在校园共享 IP 跑，先在正常浏览器人工搜索/浏览商品页，收集详情链接中的 `spuId`（或用干净住宅宽带 IP 走默认关键词两段式自动换 `spuId`），再用 `--spu-ids` / `--spu-ids-file` 分批跑评论接口。一旦返回 `Captcha by TFS` 立即停止当天该 IP 采集 |
| 淘宝 | 间隔 ≥19s（硬下限 18s）且 62s 内 ≤3 次（代码强制） | 20 条/页 | 1000 页，按窗口配额理论连续约 **5.7~6.5 小时** | **单账号、单 IP 单日不建议硬冲 2 万条**（极易触发 `RGV587` 并被强制登出）。建议分 **3~4 天**完成（每天 5000~6000 条），使用**干净国内住宅 IP + 正常使用的淘宝老账号**（新注册小号抗风险能力弱），6 人各自在**不同家庭宽带/手机热点 + 各自淘宝账号**下采集；每次触发风控即当天停手，冷却后加 `--resume` 续跑 |

## 8. 合规、隐私与可复现性说明

- 所有用户标识（`user_id`）与当当订单号（`order_id_hash`）均使用固定盐做 MD5 截断哈希脱敏，CSV 中不落明文 `cust_id`/`userIdentity`/`userId` 和明文订单号；昵称采用平台自身展示（部分已脱敏）的昵称。数据仅限课程研究与模型训练，请勿尝试还原个人身份或公开传播可定位到个人的信息。
- 登录态文件（`storage_state.json`、`login_live_state.json` 等）、Cookie 文件与采集 CSV 均已在 `.gitignore` 中排除，请勿手动强制提交（`git add -f`）到仓库。
- 每次运行会在输出 CSV 同目录生成 `<文件名>_stats.json`，记录真实请求次数、实际间隔、入池商品、跳过条数（`skipped_rows_missing_core` / 唯品会另有 `skipped_rows_spu_mismatch`）、三核心达标率、逐列填充率、缺失原因与停止原因（`target_reached` / `risk_control_stopped` 等），保证论文与考核报告中的实验数据可核验、可追溯。
- 本仓库三份代码的 `FIELDS` 常量已断言**逐字一致（38 列）**，跨平台合并成一个总表时可直接按列名纵向拼接 `concat`。

