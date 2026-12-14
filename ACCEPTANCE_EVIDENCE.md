# 验收证据包（模板，不是已完成验收）

`tests/fixtures/acceptance-evidence/manifest.template.json` 是结构化证据记录模板，`backend/schemas/acceptance-evidence.schema.json` 描述数据契约，`scripts/validate_acceptance_evidence.py` 提供离线校验。

```powershell
.\.venv\Scripts\python.exe scripts\validate_acceptance_evidence.py tests\fixtures\acceptance-evidence\manifest.template.json
```

证据等级必须如实区分：

- `mock`：替身/模拟服务，仅证明控制流或契约，不证明模型质量、网络和部署。
- `synthetic_offline`：合成材料离线样例，仅证明可重复的解析/导出契约。
- `real_material_offline`：获授权真实材料的离线核验；需记输入 SHA-256、操作、人工观察和材料范围。
- `real_service`：真实服务执行；记录服务/模型、任务 ID、时间、脱敏指标和计费授权，不记录提示词/正文/密钥。
- `human_visual`：固定导出快照的逐页视觉复核；需每页有结论，问题未清零不得标通过。

状态 `not_run` 是模板默认值。自动化测试通过不得转写为真实材料、真实模型或生产部署通过。本仓库当前没有在本轮获准使用的真实论文材料，也没有执行真实付费模型/生产环境验证；模板中的这些项保持未运行，待作者授权并提供样本后填写。
