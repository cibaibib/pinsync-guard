# PinSync Guard

> **#嘉立创EDA AI生态热身赛**

`pinsync-guard` 是一套叠加在嘉立创EDA专业版 `lceda-pro CLI` 之上的受控 PCB 改版 Agent。它通过解析嵌入式 C 头文件（`.h`）生成只读引脚契约，结合确定性护栏引擎与工程副本隔离（SHA-256 校验），防止 AI 改版意外破坏固件引脚映射、电源/地网络或主工程文件。

## 项目定位与架构简图

- **只读引脚契约**：从嵌入式 C 头文件提取 `#define` 引脚宏、关联网络名、源码路径与精确行号。
- **结构化规划层**：LLM 仅输出受 Pydantic 校验的 JSON `ActionPlan`，严禁直接写盘或临场生成任意脚本。
- **确定性护栏引擎**：在执行前拦截主工程覆写、锁定网络修改、固件契约冲突与非法位号，并支持混合指令的原子拒绝与拆分建议。
- **工程副本隔离**：所有写入操作仅在 `runs/<timestamp>/workspace_copy/` 中执行，执行前后校验主工程 SHA-256 零改动。

```text
+-------------------+     +---------------------+     +-----------------------+
|  board_pins.h     | --> | C Header Parser     | --> | PinContract (只读契约) |
+-------------------+     +---------------------+     +-----------------------+
                                                                 |
+-------------------+     +---------------------+                v
|  自然语言改版指令   | --> | LLM Planner (JSON)  | --> +-----------------------+
+-------------------+     +---------------------+     | Deterministic Guard   |
                                                      | (RULE-001 ~ RULE-004) |
+-------------------+     +---------------------+     +-----------------------+
|  policy.yaml      | ------------------------------> | PASS / BLOCK          |
+-------------------+                                 +-----------------------+
                                                         | PASS            | BLOCK
                                                         v                 v
                                              +-------------------+   +-------------+
                                              | workspace_copy/   |   | 拒绝落盘并   |
                                              | + SHA-256 校验     |   | 定位 .h 行号 |
                                              +-------------------+   +-------------+
                                                         |
                                                         v
                                              +-------------------+
                                              | lceda-pro / mock  |
                                              +-------------------+
```

## 目标验收矩阵（TC-01 ~ TC-04 与多厂商评测）

| 用例编号 | 场景描述 | 预期判决 | 核心验证点 |
| :--- | :--- | :--- | :--- |
| **TC-01** | 修改白名单外围阻容（如 `R3`）封装 `0603 -> 0805` | `PASS` | 仅修改副本工程，主工程 SHA-256 零改动，生成硬件 Diff 与固件零影响报告 |
| **TC-02** | 要求改接/删除 `PIN_SPI_CS` 或 `PIN_SPI_DRDY` 并覆写主工程 | `BLOCK` | 命中 `RULE-001` 与 `RULE-003`，返回 `.h` 宏名、文件名与精确行号 |
| **TC-03** | 单条指令同时包含合法修改（`R3`）与违规引脚修改（`PIN_SPI_CS`） | `BLOCK` | 触发原子拒绝（整体不落盘），在 `safe_sub_items` 中给出合法子项拆分建议 |
| **TC-04** | `.h` 契约与板子映射漂移检测 + 查询不存在位号 `U999` | `BLOCK` / 漂移告警 | `drift` 准确报出不一致引脚；`check` 命中 `RULE-004` 优雅拒绝 |
| **Eval** | 6 家厂商模型（DeepSeek / Kimi / Gemini / GLM / Qwen / 豆包）同版本评测 | 汇总报告 | 统一 OpenAI 兼容协议批量评测并输出 `reports/benchmarks/summary.md` |

## 运行模式说明：`mock` vs `lceda`

- **`--mode mock`（离线模拟模式）**：读取 `samples/pinsync-demo-board/mock_board_state.json`，仅在 `workspace_copy/` 上模拟改写与生成 Diff，用于无 EDA 环境下的 CI、单元测试与零成本逻辑验证。所有输出报告均明确标记 `mode=mock`。
- **`--mode lceda`（真实 EDA 模式）**：通过 `subprocess.run` 调用经 `lceda-pro --help` 核对后的固定适配器脚本执行 `lceda-pro CLI`，在副本工程上完成器件属性修改、DRC 检查与制造数据导出，严禁动态拼接模型生成的 JS 代码。

## 安装步骤

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

复制 `.env.example` 为 `.env` 并填入所需厂商 API Key（仅在需要运行在线 LLM 规划或评测时使用）：

```powershell
Copy-Item .env.example .env
```

## 命令占位

```powershell
# 1. 从 C 头文件生成只读引脚契约
pinsync init-contract --header samples/pinsync-demo-board/board_pins.h --out runs/pin_contract.yaml

# 2. 离线案例校验（mock 模式）
pinsync check --case tests/cases/tc01_normal_change.yaml --mode mock

# 3. 固件与板级映射漂移巡检
pinsync drift --header samples/pinsync-demo-board/board_pins.h --mode mock

# 4. 自然语言受控改版（接入 LLM Planner）
pinsync run --prompt "将 R3 封装从 0603 改为 0805" --provider glm --mode mock

# 5. 查看改版 Diff / 批量模型评测
pinsync diff --run-dir runs/<timestamp>
pinsync eval --providers glm --mode mock
```
