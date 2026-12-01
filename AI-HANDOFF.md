# 作业安全、危化品台账与隐患整改 · AI 交接

仓库 `lanxinova/plant-safety`，默认分支 `main`，本指南核对的源码提交 `c8dd9699542f86004f6b11e1a29bffbe948f1119`。

## 接手顺序

读取 [AGENTS.md](AGENTS.md)、[README.md](README.md) 和主仓 [AI 导入指南](https://github.com/lanxinova/smart-power-plant/blob/main/AI-IMPORT.md)。开发前对照中央任务台账、目标分支和 Git 状态。复现时按需检出本页固定提交。

## 业务链路

- 危化品链路：登记危化品和出入库 → 辨识作业风险并核查措施 → 缺项转隐患 → 整改及复查。
- 燃料作业安全链路：将燃料作业风险及管控措施挂入核查项（含虚构规程条款只读引用） → 记录适用性与现场核查证据 → 未落实措施经确认幂等转为既有隐患单（重复提交仅生成一项） → 整改复核后从措施反查完整整改销号记录。

## 源码入口

- [backend/app/api/fuel_safety.py](backend/app/api/fuel_safety.py)
- [backend/app/api/chemical.py](backend/app/api/chemical.py)
- [backend/app/api/safety_checks.py](backend/app/api/safety_checks.py)
- [backend/app/api/hazards.py](backend/app/api/hazards.py)
- [backend/app/api/integration.py](backend/app/api/integration.py)
- [frontend/src/pages/ChemicalSafety.tsx](frontend/src/pages/ChemicalSafety.tsx)

## 改动时优先核查

- 查物料出入库的版本冲突、库存与流水原子性、作业核查重复提交，以及核查项与隐患的归属。
- 跨仓接收同时核对设备端交付和本仓回执，保留已有用例中的角色隔离。

## 局部回归

按仓内 README 和 [CI 配置](.github/workflows/quality.yml) 安装依赖。建议先在新终端复跑任务相关用例，再按 CI 扩大验证范围。

```bash
cd backend
python -m pytest -q tests/test_fuel_safety.py tests/test_chemical_safety.py tests/test_check_hazard_ownership.py tests/test_hazard_deadlines.py
```

界面改动在 `frontend/` 运行 `npm ci && npm run build`。交接时保存实际 SHA、复跑结果与未覆盖边界。演示和验证使用虚构数据。
