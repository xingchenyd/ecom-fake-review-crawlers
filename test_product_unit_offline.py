# -*- coding: utf-8 -*-
"""通用商品粒度模式离线自测（Mock 客户端，全程零联网、零真实 sleep、无需登录）。

验证目标：仓库不绑定任何固定类别画像或分工，任意自定义类别均可直接采集并通过统一 38 列验收：
1. 仓库已移除 category_profiles.py 硬编码画像模块，--category-profile 无 choices 白名单（仅作 --category-name 兼容别名）。
2. 自定义类别名 + 自定义关键词（--keywords / --keywords-file）：
   传了自定义词后只搜自定义词，绝不混入内置全品类关键词（除非显式加 --include-default-keywords）；
   当当商品模式不自动混入内置种子 pid。
3. --include-words（支持 re: 正则）与 --exclude-words（支持 re: 正则，优先级高于包含词）精确过滤标题；
   category 列固定写自定义类别名，命中包含词写入 extra_json.sub_category。
4. 当当默认排除图书，显式加 --include-books 后可正常采集图书类别。
5. --resume 不丢旧行、spu_id 唯一、非 NA review_id 唯一；非空输出不加 --resume/--overwrite 退出码 4。
6. 淘宝两阶段脚本通用类别 + --no-review 模式：评论列严格 NA、不生成评论副表、详情非评论字段补齐完整。
7. 所有产物 verify_rows(unit="product") 全部 PASS，三核心 100%。
"""
import argparse
import csv
import json
import os
import re
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
os.chdir(REPO)

# 仓库必须已彻底移除硬编码画像模块
try:
    import category_profiles  # noqa: F401
    raise AssertionError("仓库中不应再存在 category_profiles.py 模块！")
except ImportError:
    pass

import category_utils as cu
import verify_output as vo
import vip_crawler as vip
import dangdang_crawler as dd
import xianyu_crawler as xy
import taobao_20k_crawler as tb20k

# 全程禁真实 sleep
time.sleep = lambda s: None
vip.time.sleep = lambda s: None
dd.time.sleep = lambda s: None
xy.time.sleep = lambda s: None
tb20k.time.sleep = lambda s: None
tb20k.prevent_sleep = lambda enable=True: None

# -------------------------------------------------------------------------
# 通用过滤辅助函数单测
# -------------------------------------------------------------------------
assert cu.parse_word_list("露营灯, 营地灯，马灯\n露营灯") == ["露营灯", "营地灯", "马灯"]
assert cu.match_generic_category("户外露营灯超长续航", "露营灯", "灯罩")[0] is True
assert cu.match_generic_category("露营灯替换灯罩配件", "露营灯", "灯罩") == (False, None)  # 排除词优先于包含词
assert cu.match_generic_category("儿童玩具灯仿真露营灯", "露营灯", ["re:玩具灯"]) == (False, None)
assert cu.match_generic_category("卧室床头小夜灯", "露营灯", None) == (False, None)
assert cu.match_generic_category("完全任意商品标题", None, None) == (True, None)

# 关键词解析规则：自定义优先且不混内置词
ns = argparse.Namespace(category_name="露营照明", category_profile="", keywords="露营灯,马灯",
                        keywords_file="", include_words="露营灯,马灯", exclude_words="灯罩",
                        include_default_keywords=False)
opts = cu.resolve_category_args(ns)
kws = cu.resolve_product_keyword_list(opts, ["咖啡", "保温杯", "手机壳"])
assert kws == ["露营灯", "马灯"], f"自定义关键词被内置词污染: {kws[:10]}"

# 显式 --include-default-keywords 才追加内置词
ns2 = argparse.Namespace(**{**vars(ns), "include_default_keywords": True})
kws2 = cu.resolve_product_keyword_list(cu.resolve_category_args(ns2), ["咖啡", "保温杯"])
assert kws2[:2] == ["露营灯", "马灯"] and "咖啡" in kws2

# 仅传 --category-name 未传关键词时，用类别名本身搜索
ns3 = argparse.Namespace(**{**vars(ns), "keywords": ""})
assert cu.resolve_product_keyword_list(cu.resolve_category_args(ns3), ["咖啡"]) == ["露营照明"]

# --category-profile 作为 --category-name 兼容别名（任意字符串均可，无白名单）
ns4 = argparse.Namespace(**{**vars(ns), "category_name": "", "category_profile": "工业传感器"})
opts4 = cu.resolve_category_args(ns4)
assert opts4["category_name"] == "工业传感器"
print("[PASS] 通用类别工具函数单测通过（关键词不污染、正则过滤、别名兼容、白名单已取消）")

# -------------------------------------------------------------------------
# 任意自定义类别测试语料（全部不在任何旧预设画像内）
# -------------------------------------------------------------------------
CAT_NAME = "露营照明"
CUSTOM_KWS = ["露营灯", "营地氛围灯", "充电马灯"]
INC_WORDS = ["露营灯", "营地灯", "马灯"]
EXC_WORDS = ["灯罩", "替换电池", "re:玩具灯"]

GOOD_TITLES = [
    "山力士露营灯超长续航户外帐篷照明灯",
    "复古充电马灯手提营地氛围灯",
    "户外LED营地灯便携磁吸挂灯",
    "折叠太阳能露营灯应急野营灯",
]
BAD_TITLES = [
    "露营灯替换灯罩灯壳配件通用",     # 命中包含词“露营灯”但命中排除词“灯罩”
    "卧室床头小夜灯护眼阅读台灯",     # 不含任何包含词
    "儿童玩具灯仿真露营灯模型摆件",   # 含“露营灯”但命中正则排除 re:玩具灯
]
ALLOWED_SUBS = set(INC_WORDS)


def is_title_ok(title):
    return cu.match_generic_category(title, INC_WORDS, EXC_WORDS)[0]


def check_rows_pass(csv_path, plat, expect_min, expect_cat=CAT_NAME, check_title_rule=True):
    rows = vo.read_csv_rows(csv_path)
    rep = vo.verify_rows(rows, platform=plat, unit="product", min_products=expect_min)
    if not rep["passed"]:
        bad = {k: v["msg"] for k, v in rep["checks"].items() if not v["ok"]}
        raise AssertionError(f"{plat} verify_rows 未通过: {bad}")
    assert len(rows) == len({r["spu_id"] for r in rows}), "spu_id 不唯一"
    for r in rows:
        if expect_cat is not None:
            assert r["category"] == expect_cat, f"category 列不等于自定义类别名: {r['category']} != {expect_cat}"
        if check_title_rule:
            assert is_title_ok(r["product_title"]), f"非本类/命中排除词的商品混入: {r['product_title']}"
        ex = json.loads(r["extra_json"])
        assert isinstance(ex, dict)
        assert r["truth_label"] == "NA"
    return rows


def run_main(mod, argv):
    old_argv = sys.argv
    sys.argv = argv
    try:
        return mod.main()
    finally:
        sys.argv = old_argv


def expect_exit_4(mod, argv, label):
    got = None
    try:
        run_main(mod, argv)
    except SystemExit as e:
        got = e.code
    assert got == 4, f"{label}: 预期拒绝覆盖退出码 4，实际 {got}"


# =========================================================================
# 1. 唯品会 Mock：自定义类别“露营照明” + --keywords-file + 包含/排除词
# =========================================================================
vip_titles_db = {}
SPU_TITLE_DIRECT = {}
VIP_KWS_SEEN = []
VIP_COMMENTS_CALLED = []


class MockVipClient:
    def __init__(self, state, sleep=3.0, proxy=""):
        self.has_token = True

    def search_product_ids(self, kw, page_offset=0, batch=60):
        VIP_KWS_SEEN.append(kw)
        out = []
        pool = GOOD_TITLES + BAD_TITLES
        pno = page_offset // 60
        for i in range(8):
            t = pool[(i + pno) % len(pool)]
            pid = str(690000000000000000 + pno * 100000 + (sum(ord(c) for c in kw) % 997) * 10 + i)
            vip_titles_db[pid] = t
            out.append(pid)
        return out

    def map_product_ids_to_spu(self, product_ids):
        res = []
        for p in product_ids:
            s = "9" + str(p)[-10:]
            t = vip_titles_db.get(str(p), GOOD_TITLES[0])
            SPU_TITLE_DIRECT[s] = t
            res.append({"spu_id": s, "product_id": str(p), "brand_sn": "CAMP01", "title": t})
        return res

    def get_comments(self, spu_id, page=1, page_size=20, referer="https://detail.vip.com/"):
        VIP_COMMENTS_CALLED.append(str(spu_id))
        t = SPU_TITLE_DIRECT.get(str(spu_id), GOOD_TITLES[0])
        return [{
            "reputationProduct": {
                "spuIdStr": str(spu_id), "goodsName": t, "vipShopPrice": "139.00", "marketPrice": "259.00",
                "squareImage": f"https://img.vip.com/sq_{spu_id}.jpg", "goodsImage": f"https://img.vip.com/g_{spu_id}.jpg",
                "cat3Id": 390888, "brandName": "山力士", "brandSn": "CAMP01", "goodsId": "10001", "skuId": "SKU1",
            },
            "reputation": {
                "reputationId": f"RV{spu_id}", "content": "露营亮度足够，续航不错", "postTime": 1735689600000,
                "usefulCount": 2, "satisfiedStatus": "VERY_SATISFIED", "imageList": [{"url": f"https://img.vip.com/rv_{spu_id}.jpg"}],
            },
            "reputationUser": {"authorName": "露营玩家", "authorUid": 7788, "memberLvl": "5"},
        }]


vip.VipClient = MockVipClient

tmp = tempfile.mkdtemp(prefix="generic_mock_")
try:
    kw_file = os.path.join(tmp, "custom_kws.txt")
    with open(kw_file, "w", encoding="utf-8") as f:
        f.write("充电马灯\n露营灯\n")
    vip_out = os.path.join(tmp, "vip_camp.csv")
    rc = run_main(vip, ["vip_crawler.py", "--state", "dummy.json", "--unit", "product", "--target-products", "30",
                        "--category-name", CAT_NAME, "--keywords", "露营灯,营地氛围灯",
                        "--keywords-file", kw_file, "--include-words", ",".join(INC_WORDS),
                        "--exclude-words", ",".join(EXC_WORDS), "--sleep", "3", "--out", vip_out])
    assert rc == 0, f"VIP main 返回码异常: {rc}"
    vrows = check_rows_pass(vip_out, "vip", 30)
    assert set(VIP_KWS_SEEN) == set(CUSTOM_KWS), f"VIP 搜索关键词未严格限定为自定义词: {set(VIP_KWS_SEEN)}"
    assert all(is_title_ok(SPU_TITLE_DIRECT.get(s, "")) for s in VIP_COMMENTS_CALLED), "VIP 粗筛未拦截非本类/排除词商品，白白请求了评论接口"
    subs_v = {json.loads(r["extra_json"]).get("sub_category") for r in vrows}
    assert subs_v and subs_v.issubset(ALLOWED_SUBS), f"VIP extra_json.sub_category 异常: {subs_v}"
    expect_exit_4(vip, ["vip_crawler.py", "--state", "dummy.json", "--unit", "product", "--target-products", "30",
                        "--category-name", CAT_NAME, "--keywords", "露营灯", "--out", vip_out], "VIP")
    print(f"[PASS] 唯品会任意自定义类别【{CAT_NAME}】：30 个唯一商品全过验收，只搜自定义词，粗筛拦截排除词/非本类有效，退出码4保护有效")

    # =========================================================================
    # 2. 当当 Mock：自定义类别 + 图书开关 --include-books
    # =========================================================================
    dd_pid_title = {}
    dd_pid_is_book = {}
    DD_KWS_SEEN = []
    dd_counter = [0]

    class MockDDClient:
        def __init__(self, sleep=2.0, proxy=""):
            self.sleep = sleep

        def search_products(self, kw, page=1, sort_type="sales_1"):
            DD_KWS_SEEN.append(kw)
            pool = GOOD_TITLES + BAD_TITLES
            out = []
            # 每页第一个固定放一本“户外露营照明指南 图书”（标题本身也含露营灯，专门用来检验图书过滤是否独立于标题过滤）
            for is_b in ([True] + [False] * 8):
                dd_counter[0] += 1
                pid = str(3000000000 + dd_counter[0])
                if is_b:
                    t = "户外露营照明指南 露营灯选购图书"
                else:
                    t = pool[(dd_counter[0] + page) % len(pool)]
                dd_pid_title[pid] = t
                dd_pid_is_book[pid] = is_b
                out.append({"pid": pid, "name": t, "is_publication": "1" if is_b else "0",
                            "cat_paths": "01.05" if is_b else "05.01"})
            return out

        def get_product(self, pid):
            t = dd_pid_title.get(pid, GOOD_TITLES[0])
            return {
                "_ok": True, "pid": pid, "title": t, "price": "59.00", "original_price": "99.00",
                "sku_img": f"https://img3m1.ddimg.cn/sku_{pid}.jpg",
                "spu_imgs": [f"https://img3m1.ddimg.cn/spu_{pid}.jpg"],
                "category": "户外装备", "category_full_path": "运动户外 / 户外照明",
                "subname": "户外专营店", "product_attrs": {"材质": "铝合金"},
                "spu_desc": "户外便携露营灯长续航", "shop_name": "户外照明店", "shop_id": "10001",
            }

        def get_review_page1(self, prod):
            pid = prod["pid"]
            if int(pid) % 2 == 0:
                return {"app_summary": {"total_comment_num": 10}, "comments": []}
            return {"app_summary": {"total_comment_num": 5}, "comments": [{
                "review_id": f"DDR{pid}", "review_text": "亮度不错，很轻便", "review_date": "2026-01-02",
                "review_time": "12:30:00", "review_like_count": "2", "review_imgs": [f"https://img3m1.ddimg.cn/buyer_{pid}.jpg"],
                "sku_spec": "颜色：暖光", "user_id_raw": f"u{pid}",
            }]}

    dd.DangdangMobileClient = MockDDClient
    dd_out = os.path.join(tmp, "dd_camp.csv")
    rc_dd = run_main(dd, ["dangdang_crawler.py", "--unit", "product", "--target-products", "25",
                          "--category-name", CAT_NAME, "--keywords", "露营灯,营地氛围灯",
                          "--include-words", ",".join(INC_WORDS), "--exclude-words", ",".join(EXC_WORDS),
                          "--sleep", "2", "--out", dd_out])
    assert rc_dd == 0, f"DD main 返回码异常: {rc_dd}"
    drows = check_rows_pass(dd_out, "dangdang", 25)
    assert set(DD_KWS_SEEN) == {"露营灯", "营地氛围灯"}, f"DD 商品模式关键词异常: {set(DD_KWS_SEEN)}"
    assert not any(dd_pid_is_book.get(r["spu_id"]) for r in drows), "未加 --include-books 时混入了图书商品！"
    assert any(r["review_id"] == "NA" for r in drows), "商品模式应允许无评论但三核心完整的商品行"
    print(f"[PASS] 当当任意自定义类别【{CAT_NAME}】（默认不含图书）：25 个唯一商品全过验收，只搜自定义词且不混入内置种子")

    # 显式 --include-books + 图书类别名，验证能正常采集图书
    dd_book_out = os.path.join(tmp, "dd_book.csv")
    rc_ddb = run_main(dd, ["dangdang_crawler.py", "--unit", "product", "--target-products", "8",
                           "--category-name", "户外图书", "--keywords", "露营图书",
                           "--include-books", "--include-words", "图书",
                           "--sleep", "2", "--out", dd_book_out])
    assert rc_ddb == 0, f"DD --include-books main 返回码异常: {rc_ddb}"
    brows = check_rows_pass(dd_book_out, "dangdang", 8, expect_cat="户外图书", check_title_rule=False)
    assert all("图书" in r["product_title"] and dd_pid_is_book.get(r["spu_id"]) for r in brows), "--include-books 未真正放行图书候选"
    print(f"[PASS] 当当爬图书类（--include-books）：{len(brows)} 个唯一图书商品全过验收（category='户外图书'）")

    # 再验证不带 --category-name、仅 --include-words 过滤时，category 列自动归通用一级大类
    dd_l1_out = os.path.join(tmp, "dd_l1_only.csv")
    rc_l1 = run_main(dd, ["dangdang_crawler.py", "--unit", "product", "--target-products", "10",
                          "--keywords", "露营灯", "--include-words", "露营灯",
                          "--sleep", "2", "--out", dd_l1_out])
    assert rc_l1 == 0
    l1rows = check_rows_pass(dd_l1_out, "dangdang", 10, expect_cat=None, check_title_rule=False)
    assert all(r["category"] in cu.L1_SET for r in l1rows), "未传 --category-name 时 category 未归入通用一级大类"
    print(f"[PASS] 不传 --category-name 时自动归入通用一级大类（实际 {set(r['category'] for r in l1rows)}）")

    # =========================================================================
    # 3. 闲鱼 Mock：--category-profile 任意别名 + 自定义类别 + --resume 不丢行
    # =========================================================================
    xy_item_meta = {}
    XY_KWS_SEEN = []

    class MockXyClient:
        def __init__(self, cookie_header, sleep=2.0, timeout=20.0):
            self.sleep = sleep

        def call(self, api, data, spm_cnt=""):
            if api == xy.SEARCH_API:
                p = data["pageNumber"]
                kw = data["keyword"]
                XY_KWS_SEEN.append(kw)
                base_idx = (sum(ord(c) for c in kw) % 500) * 1000 + (p - 1) * 30
                result_list = []
                for i in range(30):
                    idx = base_idx + i
                    iid = str(800000000 + idx)
                    t = (GOOD_TITLES + BAD_TITLES)[idx % (len(GOOD_TITLES) + len(BAD_TITLES))]
                    sid = f"seller_{iid[:8]}" if idx % 2 == 0 else f"seller_odd_{iid}"
                    xy_item_meta[iid] = (t, sid)
                    result_list.append({"data": {"item": {"main": {
                        "exContent": {"itemId": iid, "title": t},
                        "clickParam": {"args": {"item_id": iid}},
                    }}}})
                return {"data": {"resultList": result_list}}
            elif api == xy.DETAIL_API:
                iid = data["itemId"]
                t, sid = xy_item_meta[iid]
                return {"data": {
                    "itemDO": {
                        "title": t, "soldPrice": "79.00", "originalPrice": "159",
                        "imageInfos": [{"url": f"https://img.alicdn.com/seller_img_{iid}.jpg"}],
                        "desc": "闲置露营照明装备，功能正常", "area": "杭州",
                        "gmtCreate": 1735689600000,
                        "itemLabelExtList": [{"propertyText": "分类", "text": "户外装备"}],
                        "cpvLabels": [{"propertyName": "成色", "valueName": "9成新"}],
                        "wantCnt": 3, "browseCnt": 120, "collectCnt": 1, "transportFee": "6",
                    },
                    "sellerDO": {"sellerId": sid, "nick": "闲置玩家" + sid[-3:], "city": "宁波"},
                }}
            elif api == xy.RATE_API:
                sid = data["ratedUid"]
                num = re.sub(r"\D", "", sid)[-6:] or "1"
                return {"data": {"cardList": [{"cardData": {
                    "rateId": f"RATE{num.zfill(6)}", "feedback": "交易顺利发货快",
                    "gmtCreate": "1735689600123", "praiseCount": 2, "rate": 1,
                    "pictCdnUrlList": ["https://img.alicdn.com/buyer_real_pic.jpg"],
                    "raterUserNick": "买家甲", "ipAddress": "浙江",
                }}]}}
            raise RuntimeError("unexpected api " + api)

    xy.XianyuClient = MockXyClient
    cookie_file = os.path.join(tmp, "xy_state.json")
    with open(cookie_file, "w", encoding="utf-8") as f:
        json.dump({"cookies": [{"domain": ".goofish.com", "name": "_m_h5_tk", "value": "abc_123"}]}, f)

    xy_out = os.path.join(tmp, "xy_camp.csv")
    # 第一次故意只用 --category-profile 兼容别名（传任意未在白名单里的中文类别名）测试无白名单限制
    rc_xy1 = run_main(xy, ["xianyu_crawler.py", "--state", cookie_file, "--unit", "product", "--target-products", "20",
                           "--category-profile", CAT_NAME, "--keywords", "露营灯,营地氛围灯",
                           "--include-words", ",".join(INC_WORDS), "--exclude-words", ",".join(EXC_WORDS),
                           "--sleep", "2", "--out", xy_out])
    assert rc_xy1 == 0, f"闲鱼首次 main 返回码异常: {rc_xy1}"
    xrows1 = check_rows_pass(xy_out, "xianyu", 20)
    ids1 = {r["spu_id"] for r in xrows1}
    assert set(XY_KWS_SEEN) == {"露营灯", "营地氛围灯"}, f"闲鱼搜索关键词异常: {set(XY_KWS_SEEN)}"

    rc_xy2 = run_main(xy, ["xianyu_crawler.py", "--state", cookie_file, "--unit", "product", "--target-products", "35",
                           "--category-name", CAT_NAME, "--keywords", "露营灯,营地氛围灯",
                           "--include-words", ",".join(INC_WORDS), "--exclude-words", ",".join(EXC_WORDS),
                           "--sleep", "2", "--out", xy_out, "--resume"])
    assert rc_xy2 == 0, f"闲鱼 --resume main 返回码异常: {rc_xy2}"
    xrows2 = check_rows_pass(xy_out, "xianyu", 35)
    assert ids1.issubset({r["spu_id"] for r in xrows2}), "闲鱼 --resume 丢失了第一次的旧商品！"
    expect_exit_4(xy, ["xianyu_crawler.py", "--state", cookie_file, "--unit", "product", "--target-products", "35",
                       "--category-name", CAT_NAME, "--out", xy_out], "XY")
    print(f"[PASS] 闲鱼任意自定义类别【{CAT_NAME}】（含 --category-profile 无白名单兼容别名）：首次 20 -> --resume 35 全过验收，不丢旧行，退出码4保护有效")

    # =========================================================================
    # 4. 淘宝 20k 两阶段脚本 Mock：任意类别 + --no-review + 详情非评论字段全补齐
    # =========================================================================
    REVIEW_13_NA = [
        "review_id", "review_text", "review_date", "review_time", "review_like_count",
        "review_dislike_count", "review_rating", "appended_text", "merchant_reply",
        "user_id", "user_nick", "user_level", "reviewer_location",
    ]
    TB_INSTANCE = []

    class MockTbEnricher:
        def __init__(self, attach_cdp="http://127.0.0.1:9222", search_sleep=22.0, detail_sleep=15.0):
            self.attach_cdp = attach_cdp
            self.search_sleep = search_sleep
            self.detail_sleep = detail_sleep
            self.search_kws = []
            self.item_titles = {}
            self.detail_fetched = []
            TB_INSTANCE.append(self)

        def ensure_logged_in(self):
            return None

        def close(self):
            return None

        def human_break(self, a, b, msg=""):
            return None

        def _make_items(self, kw, p_no):
            items = []
            pool = GOOD_TITLES + BAD_TITLES
            for i in range(24):
                h = sum(ord(c) for c in kw) % 997
                sid = str(720000000000 + h * 100000 + p_no * 100 + i)
                t = pool[(i + p_no) % len(pool)]
                self.item_titles[sid] = t
                items.append({
                    "spu_id": sid, "title": t, "price": "128.00",
                    "img": f"https://img.alicdn.com/imgextra/tb_{sid}.jpg",
                    "shop": "户外照明旗舰店", "desc_tags": ["便携", "长续航"],
                    "is_ad": False, "pay_count_text": "1000+人付款",
                    "shop_tags": [], "promo_tags": [], "price_desc": "NA",
                })
            return items

        def search_pages_chunk(self, keyword, from_page, to_page):
            self.search_kws.append(keyword)
            for p_no in range(from_page, to_page + 1):
                yield p_no, self._make_items(keyword, p_no)

        def search_page_fetch(self, keyword, target_page_no):
            self.search_kws.append(keyword)
            return self._make_items(keyword, target_page_no)

        def fetch_detail_meta_and_html(self, item_id):
            self.detail_fetched.append(str(item_id))
            t = self.item_titles.get(str(item_id), GOOD_TITLES[0])
            meta = {
                "title": t, "price": "128.00", "original_price": None,
                "spu_images": [f"https://img.alicdn.com/imgextra/tb_{item_id}_1.jpg",
                               f"https://img.alicdn.com/imgextra/tb_{item_id}_2.jpg",
                               f"https://img.alicdn.com/imgextra/tb_{item_id}_3.jpg"],
                "val_img": {"暖光": f"https://img.alicdn.com/sku_{item_id}_a.jpg",
                            "白光": f"https://img.alicdn.com/sku_{item_id}_b.jpg"},
                "props_summary": {"灯光颜色": ["暖光", "白光"], "材质": ["铝合金"]},
                "sku_text": "灯光颜色:暖光/白光", "category": "50012345",
                "shop_id": "998877", "shop_name": "户外照明旗舰店", "shop_star": "4.9", "ship_from": "浙江宁波",
                "price_raw": "128.00", "subtitle": "户外便携长续航充电照明", "seller_id": "998877", "dsr": "4.9",
                "source": "mock_detail", "sku_price_map": {"1001": "128.00", "1002": "138.00"},
            }
            res = {
                "componentsVO": {
                    "rateVO": {"totalCount": "1.2万+", "items": [{"feedId": "SHOULD_NEVER_BE_PARSED"}]},
                    "extensionInfoVO": {"infos": [{"type": "GUARANTEE_7", "items": [{"text": ["7天无理由退换"]}]}]},
                },
                "pcTrade": {"pcBuyParams": {"current_price": "169.00", "rootCatId": "50012029",
                                            "who_pay_ship": "卖家承担运费", "region": "浙江宁波", "seller_nickname": "户外专营店"}},
                "item": {"vagueSellCount": "3000+", "videos": []},
                "skuCore": {"sku2info": {"0": {}, "1001": {"quantity": 500}, "1002": {"quantity": 300}}},
            }
            return meta, res

    tb20k.ProductSearchEnricher = MockTbEnricher
    tb_out = os.path.join(tmp, "tb_camp_24.csv")
    tb_extra = os.path.join(tmp, "tb_camp_extra.csv")
    rc_tb = run_main(tb20k, [
        "taobao_20k_crawler.py", "--target-products", "24", "--phase", "all", "--no-review",
        "--category-name", CAT_NAME, "--keywords", "露营灯,营地氛围灯", "--keywords-file", kw_file,
        "--include-words", ",".join(INC_WORDS), "--exclude-words", ",".join(EXC_WORDS),
        "--search-sleep", "22", "--detail-sleep", "15", "--out", tb_out, "--extra-reviews-out", tb_extra,
    ])
    assert rc_tb == 0, f"淘宝 20k Mock main 返回码异常: {rc_tb}"
    trows = check_rows_pass(tb_out, "taobao", 24)
    tinst = TB_INSTANCE[-1]
    assert tinst.search_kws and set(tinst.search_kws).issubset(set(CUSTOM_KWS)), f"淘宝 20k 搜索关键词被内置词污染: {set(tinst.search_kws)}"
    assert not os.path.exists(tb_extra), "--no-review 模式不应生成评论副表 CSV！"
    for r in trows:
        for c in REVIEW_13_NA:
            assert r.get(c) == "NA", f"--no-review 下 {c} 不为 NA: {r.get(c)}"
        assert r["review_image_urls"] == "[]", f"--no-review 下 review_image_urls 应为 '[]': {r['review_image_urls']}"
        ex = json.loads(r["extra_json"])
        assert ex.get("detail_enriched") is True, f"详情富化未成功标记: {ex.get('detail_enriched')}"
        assert r["original_price"] == "169.00", f"吊牌原价回退失败: {r['original_price']}"
        assert r["spu_review_count"] == "12000", f"累计评价总数规范化失败: {r['spu_review_count']}"
        assert r["shop_id"] == "998877" and r["ship_from"] == "浙江宁波"
        assert isinstance(json.loads(r["product_attrs"]), dict) and json.loads(r["product_attrs"]).get("材质") == ["铝合金"]
        assert len(json.loads(r["spu_image_urls"])) >= 2
        assert r["sku_desc"] != "NA" and "暖光" in r["sku_desc"]
        assert ex.get("total_stock_qty") == 800
        assert ex.get("category_id_raw") == "50012345"
    # 仅阶段 1 + 不传 --keywords 时默认用 --category-name 搜索（--category-name 自带搜索词回退）
    tb_disc_out = os.path.join(tmp, "tb_camp_disc_only.csv")
    rc_tbd = run_main(tb20k, [
        "taobao_20k_crawler.py", "--target-products", "10", "--phase", "discover",
        "--category-name", "宠物自动喂食器", "--include-words", "喂食",
        "--out", tb_disc_out, "--search-sleep", "22",
    ])
    # 因为 include_words='喂食' 而 Mock 标题不含“喂食”，阶段1会全部过滤导致返回码 3（未达标不凑数）——这恰好验证严格过滤！
    assert rc_tbd == 3, f"预期标题严格过滤导致未达标返回码 3，实际 {rc_tbd}"
    inst_d = TB_INSTANCE[-1]
    assert inst_d.search_kws and set(inst_d.search_kws) == {"宠物自动喂食器"}, f"未传 --keywords 时未回退用类别名搜索: {inst_d.search_kws[:5]}"
    print(f"[PASS] 淘宝两阶段任意自定义类别【{CAT_NAME}】+ --no-review：24 个商品详情富化全过验收，14 个评论列全 NA、无副表，多主图/SKU图/吊牌价/属性/库存/类目ID 全部补齐")

    print("\n=== 全部通用类别 Mock 离线测试通过（唯品会 / 当当含图书 / 闲鱼 / 淘宝两阶段，无任何固定类别绑定）===")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
