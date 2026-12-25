# -*- coding: utf-8 -*-
"""
闲鱼真实商品与卖家评价采集器（统一 38 列 FIELDS，单线程安全限速）
====================================================================
链路（2026-12-24 实测）：
1) 搜索：POST https://h5api.m.goofish.com/h5/mtop.taobao.idlemtopsearch.pc.search/1.0/
   data={"keyword":..., "pageNumber":N, "rowsPerPage":30, "fromFilter":False, ...}
   -> data.resultList[].data.item.main.exContent / clickParam.args，取 item_id、标题、主图、价格、地区、卖家昵称。
2) 商品详情：POST .../mtop.taobao.idle.pc.detail/1.0/  data={"itemId":"<id>", "needFlash":False}
   -> data.itemDO 给出完整标题 desc（描述）、imageInfos[]（全部商品图）、soldPrice、cpvLabels（品牌型号等属性）、
      itemLabelExtList（中文分类）、wantCnt、browseCnt、collectCnt；data.sellerDO 给出 sellerId、nick、city、店铺等级。
3) 卖家交易评价：POST .../mtop.idle.web.trade.rate.list/1.0/
   data={"ratedUid":"<sellerId>", "pageNumber":N, "rowsPerPage":20}
   -> data.cardList[].cardData 给出 rateId、feedback、praiseCount、gmtCreate、raterUserNick、ipAddress、rate。
   口径说明：闲鱼商品页没有商品维度评论区，评价挂在卖家名下，cardData.itemId 恒为 0；
   脚本把卖家评价作为评论辅助证据附在同卖家的商品行上，并在 extra_json 标明来源。

认证与合规约束：
- 搜索接口强制登录态，通过 --state（Playwright storage_state）或 --cookie 传入已登录 www.goofish.com 的 Cookie；
  仅从环境变量或本地文件读取，代码不内置任何凭证，凭证文件不入库。
- 单线程、默认最小请求间隔 DEFAULT_SLEEP=3.0s（硬下限 SAFE_MIN_SLEEP=2.0s，只能调高不能调低）、
  遇风控码立即停止（退出码 2）并保存已采部分，不并发、不压测、不绕过验证码/滑块/WAF。
  --no-rates 可跳过卖家评价接口，每商品只发 1 次详情请求，适合以商品图文一致性为主的研究。
- 三核心字段硬约束：product_title、price、商品主图（spu_image_urls，非买家秀图）缺任一项的行直接丢弃，
  计入 skipped_rows_missing_core；truth_label 恒为 NA。
"""
import argparse
import ast
import csv
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

APP_KEY = "34839810"
HOME_URL = "https://www.goofish.com/"
MTOP_BASE = "https://h5api.m.goofish.com/h5/{api}/1.0/"
SEARCH_API = "mtop.taobao.idlemtopsearch.pc.search"
DETAIL_API = "mtop.taobao.idle.pc.detail"
RATE_API = "mtop.idle.web.trade.rate.list"
ANNOUNCE_API = "mtop.gaia.nodejs.gaia.idle.data.gw.v2.index.get"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
SAFE_MIN_SLEEP = 2.0
DEFAULT_SLEEP = 3.0
NA = "NA"
SALT = "ec_fake_info_2026"
RISK_CODES = (
    "RGV587", "FAIL_SYS_USER_VALIDATE", "FAIL_SYS_ILLEGAL_ACCESS",
    "FAIL_SYS_SESSION_EXPIRED", "x5sec", "USER_VALIDATE", "FAIL_BIZ_CAPTCHA",
)
TOKEN_EXPIRED_CODES = ("TOKEN_EXPIRED", "TOKEN_EMPTY")

FIELDS = [
    # A 元信息与商品标识 (7)
    "platform", "record_id", "crawl_time", "product_url", "spu_id", "sku_id", "category",
    # B 商品标题/价格/属性/描述/图片 (10)
    "product_title", "price", "original_price", "product_attrs", "sku_desc", "spu_desc",
    "sku_image_urls", "spu_image_urls", "sku_review_count", "spu_review_count",
    # C 商户信息 (4)
    "shop_id", "shop_name", "ship_from", "shop_star",
    # D 评论与账号 (14)
    "review_id", "review_text", "review_date", "review_time", "review_like_count",
    "review_dislike_count", "review_rating", "review_image_urls", "appended_text", "merchant_reply",
    "user_id", "user_nick", "user_level", "reviewer_location",
    # E 判假特征、标签与扩展 (3)
    "image_flags", "truth_label", "extra_json",
]

RATE_TO_STAR = {"1": "5", "0": "3", "-1": "1"}
DEFAULT_KEYWORDS = "手机,笔记本电脑,相机,耳机,平板电脑,智能手表,机械键盘,显卡,充电宝,路由器"
DEFAULT_CATEGORY = "数码"


def assert_fields_match():
    """运行时从当当脚本解析 FIELDS 常量，断言 38 列逐字一致。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dangdang_crawler.py")
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    expected = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", None) == "FIELDS" for t in node.targets
        ):
            expected = ast.literal_eval(node.value)
            break
    assert expected == FIELDS, "FIELDS 与 dangdang_crawler.py 不一致"
    assert len(FIELDS) == 38


class RiskBlocked(RuntimeError):
    """命中闲鱼风控码或登录态失效，立即停止采集并保留断点。"""


def is_na(v):
    """判断字段值是否为空占位。"""
    return v in (NA, None, "", "[]", "{}")


def norm_price(v):
    """提取正数价格字符串，非正数返回 NA。"""
    if v is None or isinstance(v, (dict, list)):
        return NA
    m = re.search(r"\d+(?:\.\d+)?", str(v))
    if not m:
        return NA
    try:
        return m.group(0) if float(m.group(0)) > 0 else NA
    except ValueError:
        return NA


def norm_img(u):
    """把图片地址统一成 https，只接受明确 http(s) 链接。"""
    if not u or not isinstance(u, str):
        return NA
    u = u.strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[len("http://"):]
    return u if u.startswith("https://") else NA


def as_json(v):
    """把结构化附加字段序列化为紧凑 JSON。"""
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def pseudo_user_id(value):
    """按仓库口径对评价者昵称做加盐哈希，避免明文账号直接入库。"""
    return hashlib.md5((SALT + "|" + str(value or "")).encode("utf-8")).hexdigest()[:16]


def rich_text_plain(node):
    """递归抽取富文本描述里的纯文字节点。"""
    if isinstance(node, dict):
        if node.get("text"):
            return str(node["text"])
        return "".join(rich_text_plain(c) for c in (node.get("children") or []))
    if isinstance(node, list):
        return "".join(rich_text_plain(c) for c in node)
    return ""


class XianyuClient:
    """维护登录 Cookie、mtop 动态签名与单线程安全限速。"""

    def __init__(self, cookie_header, sleep=SAFE_MIN_SLEEP, timeout=20.0):
        self.cookies = {}
        for part in str(cookie_header or "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                self.cookies[k.strip()] = v.strip()
        self.sleep = max(float(sleep), SAFE_MIN_SLEEP)
        self.timeout = float(timeout)
        self.token = ""
        self.last_call = 0.0
        self.requests_made = 0
        self.intervals = []
        self._in_refresh = False
        self.session = urllib.request.build_opener(urllib.request.HTTPSHandler())
        self._refresh_token()

    def _headers(self):
        """构造 mtop 请求头，Cookie 随 Set-Cookie 动态更新。"""
        h = {
            "User-Agent": UA,
            "Referer": HOME_URL,
            "Origin": "https://www.goofish.com",
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        }
        if self.cookies:
            h["Cookie"] = "; ".join("%s=%s" % (k, v) for k, v in self.cookies.items())
        return h

    def _absorb_set_cookie(self, headers):
        """把响应 Set-Cookie 合并进本地 Cookie，保持签名 token 与请求头一致。"""
        for line in headers.get_all("Set-Cookie") or []:
            kv = line.split(";", 1)[0]
            if "=" not in kv:
                continue
            name, value = kv.strip().split("=", 1)
            if "Max-Age=0" in line or "Expires=Thu, 01 Jan 1970" in line:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value
        tk = self.cookies.get("_m_h5_tk", "")
        if tk:
            self.token = tk.split("_")[0]

    def _request(self, url, body=None, headers=None):
        """发一次 HTTPS 请求并返回响应文本。"""
        req = urllib.request.Request(
            url, data=body, headers=headers or self._headers(),
            method="POST" if body is not None else "GET",
        )
        try:
            with self.session.open(req, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
                self._absorb_set_cookie(resp.headers)
                return text, resp.headers
        except urllib.error.HTTPError as exc:
            raise RiskBlocked("HTTP %s: %s" % (exc.code, url)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("网络异常: %s" % exc) from exc

    def _refresh_token(self):
        """从首页或公告接口下发 _m_h5_tk，供 mtop 动态签名使用。"""
        if self._in_refresh:
            return
        self._in_refresh = True
        try:
            self._request(HOME_URL)
            if not self.token:
                # 首页未下发时调一次公开公告接口触发 token 握手
                self._mtop_once(ANNOUNCE_API, {"piUrl": "https://h5.m.goofish.com/"}, "a21ybx.home.0.0")
            if not self.token:
                raise RiskBlocked("无法获取 _m_h5_tk，请检查登录态")
        finally:
            self._in_refresh = False

    def _pace(self):
        """单线程固定间隔，保护账号与平台接口。"""
        elapsed = time.time() - self.last_call
        gap = max(self.sleep + random.uniform(0.0, 0.4) - elapsed, 0.0)
        if gap > 0:
            time.sleep(gap)
        if self.last_call:
            self.intervals.append(round(time.time() - self.last_call, 2))
        self.last_call = time.time()

    def _mtop_once(self, api, data, spm_cnt):
        """发一次签名的 mtop 调用并校验风控码。"""
        self._pace()
        self.requests_made += 1
        data_str = as_json(data)
        t = str(int(time.time() * 1000))
        sign_str = "%s&%s&%s&%s" % (self.token, t, APP_KEY, data_str)
        sign = hashlib.md5(sign_str.encode("utf-8")).hexdigest()
        params = {
            "jsv": "2.7.2", "appKey": APP_KEY, "t": t, "sign": sign,
            "v": "1.0", "type": "originaljson", "accountSite": "xianyu",
            "dataType": "json", "timeout": "20000", "api": api,
            "sessionOption": "AutoLoginOnly", "spm_cnt": spm_cnt,
        }
        url = MTOP_BASE.format(api=api) + "?" + urllib.parse.urlencode(params)
        body = urllib.parse.urlencode({"data": data_str}).encode("utf-8")
        text, _ = self._request(url, body)
        try:
            res = json.loads(text)
        except ValueError as exc:
            raise RiskBlocked("响应不是 JSON，可能被风控页拦截: %s" % text[:120]) from exc
        ret = " ".join(str(x) for x in (res.get("ret") or []))
        if any(code in ret for code in RISK_CODES):
            raise RiskBlocked("%s 命中风控: %s" % (api, ret))
        if any(code in ret for code in TOKEN_EXPIRED_CODES):
            self._refresh_token()
            return self._mtop_once(api, data, spm_cnt)
        return res

    def call(self, api, data, spm_cnt="a21ybx.search.0.0"):
        """调用 mtop 接口，签名过期时按公开握手流程重签一次。"""
        return self._mtop_once(api, data, spm_cnt)


def load_cookie(state_path, cookie_header):
    """从 storage_state 或命令行 Cookie 读取登录态，文件不入库。"""
    if cookie_header:
        return cookie_header
    if state_path:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
        parts = []
        for c in state.get("cookies") or []:
            dom = str(c.get("domain") or "")
            if "goofish.com" in dom or "taobao.com" in dom:
                parts.append("%s=%s" % (c.get("name"), c.get("value")))
        return "; ".join(parts)
    raise SystemExit("请提供 --state <storage_state.json> 或 --cookie '<完整Cookie>'")


def parse_summary(item):
    """解析搜索结果中的商品摘要（用于拿 itemId 与关键词）。"""
    try:
        main = item["data"]["item"]["main"]
    except (KeyError, TypeError):
        return None
    ex = main.get("exContent") or {}
    args = (main.get("clickParam") or {}).get("args") or {}
    item_id = str(ex.get("itemId") or args.get("item_id") or args.get("id") or "")
    if not item_id.isdigit():
        return None
    parts = ex.get("price") or []
    price_text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)) if isinstance(parts, list) else str(parts)
    return {
        "item_id": item_id,
        "title": ex.get("title") or "",
        "area": ex.get("area") or "",
        "price": norm_price(price_text),
        "pic_url": norm_img(ex.get("picUrl")),
        "seller_nick": ex.get("userNickName") or "",
    }


def parse_detail(item_id, resp, keyword, crawl_time, category_group=DEFAULT_CATEGORY):
    """把详情响应整理成 38 列基础行，抽不出三核心字段时返回 None。"""
    data = resp.get("data") or {}
    it = data.get("itemDO") or {}
    seller = data.get("sellerDO") or {}
    if not it:
        return None

    title = str(it.get("title") or "").strip()
    price = norm_price(it.get("soldPrice"))
    images = [
        norm_img(p.get("url"))
        for p in (it.get("imageInfos") or [])
        if isinstance(p, dict) and p.get("url")
    ]
    images = [u for u in images if u != NA]
    if not (title and price and images):
        return None

    desc = str(it.get("desc") or "")
    if not desc and isinstance(it.get("richTextDesc"), str) and it["richTextDesc"].strip().startswith("{"):
        try:
            desc = rich_text_plain(json.loads(it["richTextDesc"]))
        except ValueError:
            desc = ""

    category = NA
    for label in (it.get("itemLabelExtList") or []):
        if isinstance(label, dict) and label.get("propertyText") == "分类" and label.get("text"):
            category = str(label["text"])
            break

    attrs = ";".join(
        "%s:%s" % (c.get("propertyName"), c.get("valueName"))
        for c in (it.get("cpvLabels") or [])
        if isinstance(c, dict) and c.get("propertyName") and c.get("valueName")
    )
    credit = ((seller.get("idleFishCreditTag") or {}).get("trackParams") or {}).get("sellerLevel")
    ship_from = str(it.get("area") or seller.get("publishCity") or seller.get("city") or NA)
    gmt = it.get("gmtCreate")
    publish = (datetime.fromtimestamp(int(gmt) / 1000).strftime("%Y-%m-%d %H:%M:%S")
               if str(gmt).isdigit() else NA)

    row = {k: NA for k in FIELDS}
    row.update({
        "platform": "xianyu",
        "record_id": "xy_i_%s" % item_id,
        "crawl_time": crawl_time,
        "product_url": "%sitem?id=%s" % (HOME_URL, item_id),
        "spu_id": item_id,
        "sku_id": NA,
        "category": category,
        "product_title": title,
        "price": price,
        "original_price": norm_price(it.get("originalPrice")),
        "product_attrs": attrs if attrs else NA,
        "sku_desc": NA,
        "spu_desc": desc if desc else NA,
        "sku_image_urls": as_json(images[:1]),
        "spu_image_urls": as_json(images),
        "sku_review_count": NA,
        "spu_review_count": NA,
        "shop_id": str(seller.get("sellerId") or NA),
        "shop_name": str(seller.get("nick") or NA),
        "ship_from": ship_from,
        "shop_star": str(credit) if credit not in (None, "") else NA,
        "image_flags": NA,
        "truth_label": NA,
        "extra_json": as_json({
            "keyword": keyword,
            "category_group": category_group,
            "publish_time": publish,
            "want_cnt": it.get("wantCnt"),
            "browse_cnt": it.get("browseCnt"),
            "collect_cnt": it.get("collectCnt"),
            "transport_fee": it.get("transportFee"),
            "item_status": it.get("itemStatusStr"),
            "category_id": it.get("categoryId"),
            "seller_id": seller.get("sellerId"),
            "review_source": "seller_trade_rate",
            "review_item_id": 0,
        }),
    })
    return row, str(seller.get("sellerId") or "")


def parse_rates(resp):
    """解析卖家交易评价列表，返回逐条评论字典。"""
    data = resp.get("data") or {}
    out = []
    for card in (data.get("cardList") or []):
        c = (card or {}).get("cardData") or {}
        rate_id = c.get("rateId")
        if rate_id is None:
            continue
        feedback = str(c.get("feedback") or "").strip()
        gmt = str(c.get("gmtCreate") or "").strip()
        pics = [norm_img(u) for u in (c.get("pictCdnUrlList") or [])]
        pics = [u for u in pics if u != NA]
        out.append({
            "review_id": str(rate_id),
            "review_text": feedback if feedback else NA,
            "review_date": gmt[:10] if len(gmt) >= 10 else NA,
            "review_time": gmt if gmt else NA,
            "review_like_count": str(c.get("praiseCount")) if c.get("praiseCount") is not None else NA,
            "review_dislike_count": NA,
            "review_rating": RATE_TO_STAR.get(str(c.get("rate")), NA),
            "review_image_urls": as_json(pics) if pics else "[]",
            "appended_text": NA,
            "merchant_reply": NA,
            "user_id": pseudo_user_id(c.get("raterUserNick") or rate_id),
            "user_nick": str(c.get("raterUserNick") or NA),
            "user_level": NA,
            "reviewer_location": str(c.get("ipAddress") or NA),
        })
    return out


def build_fallback_row(summary, keyword, crawl_time, category_group):
    """详情接口缺字段时用搜索摘要兜底，仍缺三核心字段则返回 None。"""
    title = str(summary.get("title") or "").strip()
    price = norm_price(summary.get("price"))
    img = norm_img(summary.get("pic_url"))
    if not (title and price and img != NA):
        return None
    row = {k: NA for k in FIELDS}
    row.update({
        "platform": "xianyu",
        "record_id": "xy_i_%s" % summary["item_id"],
        "crawl_time": crawl_time,
        "product_url": "%sitem?id=%s" % (HOME_URL, summary["item_id"]),
        "spu_id": summary["item_id"],
        "category": NA,
        "product_title": title,
        "price": price,
        "sku_image_urls": as_json([img]),
        "spu_image_urls": as_json([img]),
        "ship_from": str(summary.get("area") or NA),
        "shop_name": str(summary.get("seller_nick") or NA),
        "extra_json": as_json({
            "keyword": keyword, "category_group": category_group,
            "detail_fallback": True, "review_source": "seller_trade_rate", "review_item_id": 0,
        }),
    })
    return row, ""


def core_ok(row):
    """校验单行的三个核心字段。"""
    return bool(
        not is_na(row.get("product_title"))
        and norm_price(row.get("price")) != NA
        and not is_na(row.get("sku_image_urls"))
        and not is_na(row.get("spu_image_urls"))
    )


def build_stats(rows, client, limit, elapsed, stopped_reason, skipped_core,
                keywords, category_group, pool_size, resume_used=False, fetch_rates=True):
    """生成与三平台一致的核验统计 JSON。"""
    n = len(rows)
    fill = {}
    for c in FIELDS:
        cnt = sum(1 for r in rows if not is_na(r.get(c)))
        fill[c] = {"count": cnt, "pct": round(cnt * 100.0 / n, 2) if n else 0.0}
    core_all = sum(1 for r in rows if core_ok(r))
    avg_gap = round(sum(client.intervals) / len(client.intervals), 2) if client.intervals else 0.0
    return {
        "platform": "xianyu",
        "login_required": True,
        "login_note": "搜索接口强制登录态，通过 --state 或 --cookie 传入已登录 goofish.com 的 Cookie。",
        "network_mode": "HTTPS 直连 h5api.m.goofish.com，标准 mtop 动态签名",
        "channel": "mtop.taobao.idlemtopsearch.pc.search + mtop.taobao.idle.pc.detail + mtop.idle.web.trade.rate.list",
        "category_group": category_group,
        "keywords": keywords,
        "rates_enabled": fetch_rates,
        "resume_used": resume_used,
        "requested_limit": limit,
        "collected_rows": n,
        "total_rows_in_csv": n,
        "unique_review_id": len({r["review_id"] for r in rows if not is_na(r["review_id"])}),
        "unique_record_id": len({r["record_id"] for r in rows}),
        "unique_spu_id": len({r["spu_id"] for r in rows}),
        "unique_shop_id": len({r["shop_id"] for r in rows if not is_na(r["shop_id"])}),
        "search_pool_size": pool_size,
        "requests_made": client.requests_made,
        "sleep_seconds_actual": client.sleep,
        "avg_request_interval_seconds": avg_gap,
        "elapsed_seconds": round(elapsed, 2),
        "stopped_reason": stopped_reason,
        "skipped_rows_missing_core": skipped_core,
        "core_check": {
            "product_title_filled": sum(1 for r in rows if not is_na(r.get("product_title"))),
            "price_filled": sum(1 for r in rows if norm_price(r.get("price")) != NA),
            "sku_image_urls_filled": sum(1 for r in rows if not is_na(r.get("sku_image_urls"))),
            "spu_image_urls_filled": sum(1 for r in rows if not is_na(r.get("spu_image_urls"))),
            "all_three_core_ok_rows": core_all,
            "all_three_core_ok_pct": round(core_all * 100.0 / n, 2) if n else 0.0,
        },
        "field_fill": fill,
        "missing_reasons": {
            "sku_id": "闲鱼无 SKU 维度编号",
            "original_price": "详情接口 originalPrice 多为 0，未提供有效划线价时记 NA",
            "sku_desc": "闲鱼无 SKU 规格描述",
            "sku_review_count": "平台不提供 SKU 维度评论总数",
            "spu_review_count": "闲鱼商品页没有商品维度评论区，评论总数为 NA",
            "review_dislike_count": "卖家评价接口不返回点踩总数",
            "appended_text": "卖家评价接口未下发追评正文",
            "merchant_reply": "卖家评价接口未下发商家回复",
            "user_level": "评价者无等级字段",
            "image_flags": "闲鱼不提供平台原生图像审核标签",
            "truth_label": "爬取阶段恒为 NA，待后续规则/人工/模型标注",
        },
    }


def collect(client, keywords, pages, limit, resume_ids, out_path, category_group,
            max_rates_per_item=2, fetch_rates=True, item_ids=None, max_search_requests=20):
    """按关键词搜索或按商品ID列表取详情与卖家评价，写出 38 列 CSV 与核验统计。"""
    t0 = time.time()
    summaries = []
    seen = set()
    search_reqs = 0
    if item_ids:
        # 直接指定商品ID可完全跳过搜索接口，避免搜索配额耗尽后连带详情被风控
        for i in item_ids:
            if i not in seen:
                seen.add(i)
                summaries.append({"item_id": i, "title": "", "area": "",
                                  "price": NA, "pic_url": NA, "seller_nick": "",
                                  "keyword": keywords[0] if keywords else ""})
    pool_target = None if item_ids else max(min(limit, 150), 30)
    for kw in (() if item_ids else keywords):
        max_page = pages if pages > 0 else 5
        for page in range(1, max_page + 1):
            if search_reqs >= max_search_requests:
                break
            if pool_target and len(summaries) >= pool_target:
                break
            payload = {
                "pageNumber": page,
                "keyword": kw,
                "fromFilter": False,
                "rowsPerPage": 30,
                "sortValue": "",
                "sortField": "",
                "customDistance": "",
                "gps": "",
                "propValueStr": {"searchFilter": ""},
                "customGps": "",
                "searchReqFromPage": "pcSearch",
                "extraFilterValue": "{}",
                "userPositionJson": "{}",
            }
            res = client.call(SEARCH_API, payload, "a21ybx.search.0.0")
            search_reqs += 1
            result_list = (res.get("data") or {}).get("resultList") or []
            for entry in result_list:
                s = parse_summary(entry)
                if s and s["item_id"] not in seen:
                    seen.add(s["item_id"])
                    s["keyword"] = kw
                    summaries.append(s)
            if "NoneOfResult" in str(res) or not result_list:
                break

    rows = []
    if resume_ids and os.path.exists(out_path):
        with open(out_path, encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
    rate_cache = {}
    used_rate_ids = set()
    skipped_core = 0
    stopped_reason = "target_reached"
    crawl_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        for idx, s in enumerate(summaries, 1):
            if len(rows) >= limit:
                break
            if s["item_id"] in resume_ids:
                continue
            try:
                detail = client.call(DETAIL_API, {"itemId": s["item_id"], "needFlash": False},
                                     "a21ybx.item.detail.0.0")
                parsed = parse_detail(s["item_id"], detail, s["keyword"], crawl_time, category_group)
                if not parsed:
                    parsed = build_fallback_row(s, s["keyword"], crawl_time, category_group)
                if not parsed:
                    skipped_core += 1
                    continue
                base, seller_id = parsed
                rates = []
                if fetch_rates and seller_id:
                    if seller_id not in rate_cache:
                        r = client.call(RATE_API, {"ratedUid": seller_id, "pageNumber": 1, "rowsPerPage": 20},
                                        "a21ybx.item.detail.0.0")
                        rate_cache[seller_id] = parse_rates(r)
                    rates = rate_cache[seller_id]
                fresh = [rv for rv in rates if rv["review_id"] not in used_rate_ids]
                picked = fresh[:max_rates_per_item]
                for rv in picked:
                    used_rate_ids.add(rv["review_id"])
                if picked:
                    for rv in picked[:max(1, limit - len(rows))]:
                        row = dict(base)
                        row.update(rv)
                        row["record_id"] = "xy_r_%s_%s" % (s["item_id"], rv["review_id"])
                        rows.append(row)
                else:
                    rows.append(base)
                if idx % 20 == 0:
                    print("已处理 %d 个商品，输出 %d 行" % (idx, len(rows)), flush=True)
            except RiskBlocked:
                raise
            except (RuntimeError, ValueError) as exc:
                print("跳过商品 %s: %s" % (s["item_id"], str(exc)[:120]), file=sys.stderr)
                continue
    except RiskBlocked as exc:
        stopped_reason = "risk_control_stopped: %s" % str(exc)[:160]
        _write_csv(out_path, rows)
        _write_stats(out_path, rows, client, limit, time.time() - t0, stopped_reason,
                     skipped_core, keywords, category_group, len(summaries), bool(resume_ids),
                     fetch_rates)
        raise
    if len(rows) < limit:
        stopped_reason = "search_exhausted"
    _write_csv(out_path, rows)
    _write_stats(out_path, rows, client, limit, time.time() - t0, stopped_reason,
                 skipped_core, keywords, category_group, len(summaries), bool(resume_ids),
                 fetch_rates)
    return len(rows), skipped_core, len(rate_cache), stopped_reason


def _write_stats(out_path, rows, client, limit, elapsed, stopped_reason,
                 skipped_core, keywords, category_group, pool_size, resume_used=False,
                 fetch_rates=True):
    """写出核验统计 JSON。"""
    stats = build_stats(rows, client, limit, elapsed, stopped_reason, skipped_core,
                        keywords, category_group, pool_size, resume_used, fetch_rates)
    stats_path = os.path.splitext(out_path)[0] + "_stats.json"
    with open(stats_path, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    return stats_path


def _write_csv(path, rows):
    """写出统一 38 列 CSV。"""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def load_resume_ids(path):
    """从已有 CSV 读取已采商品编号，供断点续跑跳过。"""
    if not path or not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8-sig") as f:
        return {r.get("spu_id") for r in csv.DictReader(f) if r.get("spu_id")}


def main():
    assert_fields_match()
    ap = argparse.ArgumentParser(description="闲鱼真实商品与卖家评价采集器（38列统一字段，默认数码品类）")
    ap.add_argument("--state", default="", help="Playwright storage_state.json（含 goofish.com 登录 Cookie）")
    ap.add_argument("--cookie", default="", help="已登录 www.goofish.com 的完整 Cookie 字符串")
    ap.add_argument("--keywords", default=DEFAULT_KEYWORDS, help="搜索关键词，逗号分隔（默认数码品类）")
    ap.add_argument("--category", default=DEFAULT_CATEGORY, help="品类标签，写入 extra_json.category_group")
    ap.add_argument("--pages", type=int, default=0, help="每关键词搜索页数（0=自动翻页至足够样本，每页 30 条）")
    ap.add_argument("--limit", type=int, default=300, help="输出行数上限")
    ap.add_argument("--sleep", type=float, default=DEFAULT_SLEEP,
                    help="任意两次 mtop 调用最小间隔秒数（默认 %.1fs，硬下限 %.1fs，只能调高）"
                    % (DEFAULT_SLEEP, SAFE_MIN_SLEEP))
    ap.add_argument("--out", default="xianyu_300.csv", help="输出 CSV 路径")
    ap.add_argument("--resume", action="store_true", help="跳过 --out 中已采过的商品编号")
    ap.add_argument("--max-rates-per-item", type=int, default=2,
                    help="每个商品最多附几条卖家评价（评价全局不重复，默认 2）")
    ap.add_argument("--no-rates", action="store_true",
                    help="跳过卖家评价接口：每商品仅 1 次详情请求，1000 行对应 1000 个商品，风控风险最低")
    ap.add_argument("--item-ids-file", default="",
                    help="商品ID列表文件（逗号/空格/换行分隔），指定后跳过搜索接口直接采详情")
    ap.add_argument("--max-search-requests", type=int, default=20,
                    help="搜索阶段最多发起的请求次数，避免搜索配额打满后连带详情被风控")
    args = ap.parse_args()

    cookie_header = load_cookie(args.state, args.cookie)
    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    if not keywords:
        raise SystemExit("请提供至少一个搜索关键词")
    resume_ids = load_resume_ids(args.out) if args.resume else set()
    client = XianyuClient(cookie_header, args.sleep)
    item_ids = None
    if args.item_ids_file:
        with open(args.item_ids_file, encoding="utf-8") as f:
            item_ids = [x for x in re.split(r"[\s,，]+", f.read()) if x.isdigit()]
    try:
        written, skipped, sellers, reason = collect(
            client, keywords, args.pages, args.limit, resume_ids, args.out, args.category,
            args.max_rates_per_item, not args.no_rates, item_ids, args.max_search_requests,
        )
    except RiskBlocked:
        print("风控停止，已保存断点；请冷却后加 --resume 并用更高 --sleep 续跑", file=sys.stderr)
        return 2
    print("完成: 输出 %d 行，三核心缺失丢弃 %d 条，覆盖卖家 %d 个，原因=%s，文件 %s"
          % (written, skipped, sellers, reason, args.out), flush=True)
    return 0 if written >= args.limit else 3


if __name__ == "__main__":
    sys.exit(main())
