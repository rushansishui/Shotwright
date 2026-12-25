# Shotwright 开发约定

- 开工前查看 git status，阅读 docs/ARCHITECTURE.md、docs/ROADMAP.md、docs/BACKLOG.md 与对应的 docs/REQUIREMENTS.md 条目。保留工作区已有修改。
- 先判断变更归属。通用引擎、基础生产、兼容性、安全和扩展接口维护在公共核心。行业配方和客户连接器先验证付费需求，再决定是否独立交付。公共构建不得依赖私有包、商业密钥或授权服务。
- 客户原片、报价、合同、真实凭据和内部经营计划放在授权环境。示例和测试使用自制或获准公开的素材。公开说明只引用可公开访问的文件。
- 沿用入口 → 服务 → 渲染引擎 → Provider → 核心的依赖方向。新增行为补测试，变更接口同步更新使用说明。
- 按 CONTRIBUTING.md 验证变更。提交前检查暂存差异并运行 python scripts/check_public_repo.py。检查只覆盖已知路径和特征，仍须人工核对授权与敏感内容。
