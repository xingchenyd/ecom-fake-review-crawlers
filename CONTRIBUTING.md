# 协作约定

本仓库为「电商虚假信息检测」课程项目，当前由两位协作者分工维护：

- **@xingchenyd（所有者）**：负责 `dangdang_crawler.py`、`taobao_crawler.py`、`vip_crawler.py` 及仓库总体规范（`README.md`、`requirements.txt`、`.gitignore`、`.github/CODEOWNERS`）。
- **@rosefinch55**：负责新增**闲鱼**平台爬虫，以增添新文件为主。

## 文件边界（重要）

1. 只允许**新增**闲鱼爬虫相关文件，建议主脚本命名为 `xianyu_crawler.py`，如需独立依赖可新增 `requirements_xianyu.txt`。
2. **不得修改或删除**已有文件：`dangdang_crawler.py`、`taobao_crawler.py`、`vip_crawler.py`、`README.md`、`requirements.txt`、`.gitignore`、`.github/CODEOWNERS`。确实需要调整时，请在 PR 中说明原因，由所有者决定并处理。
3. 新增代码请遵循 `README.md` 中的数据与合规纪律：统一 38 列 `FIELDS` 口径、`truth_label` 恒为 `NA`、100% 真实爬取、不伪造标签、单线程安全限速、遇风控即停、不绕过验证码/滑块/WAF/接口签名。
4. 采集产物（`*.csv`、`*_stats.json`）、登录态与 Cookie 文件已由 `.gitignore` 排除，请勿 `git add -f` 强制提交。

## 提交流程

`main` 分支已启用保护：协作者**不能直接推送 `main`**，须通过 Pull Request 合入，且所有变更需代码所有者 `@xingchenyd` 审批。

```bash
git checkout main && git pull
git checkout -b feat/xianyu-crawler
# 仅新增闲鱼爬虫相关文件
git add xianyu_crawler.py
git commit -m "feat: add xianyu crawler"
git push -u origin feat/xianyu-crawler
# 在 GitHub 页面发起 PR，等待 @xingchenyd 审核合并
```
