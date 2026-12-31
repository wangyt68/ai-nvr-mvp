# agent-guard

> **Agent 写操作的安全裁决层**：让 LLM 能操作真实系统，但改前看得见字段级差异、改错按快照退回、事后可独立验链。语言无关、进程隔离、零硬件/零 GPU/零云账号。

它不替你做登录鉴权，也不保证模型意图理解正确；它保证的是**「人到底批准了什么载荷、执行前是什么状态、改错了能否退回、事后记录有没有被篡改」**。传统 RBAC 防的是「不该碰的人」，agent-guard 防的是「有权限的人被一个会出错、会中招的中间层替他做了没看清的决定」。

## 5 分钟试用（无需任何外部系统）

```bash
pip install -e ".[test]"
python -m agent_guard.cli demo
pytest -q tests
```

`demo` 会依次演示：签名 diff 提案 → 错误确认短语被拒 → 人确认执行 → 按快照撤销 → 高危无带外认证被拒 → 带外 PIN 核验 → HMAC 哈希链与只追加外锚校验通过。

## 核心机制

| 机制 | 实现 |
|---|---|
| 唯一裁决点 | `Gateway.propose → approve → execute → undo`，AI 宿主拿不到设备/数据库句柄 |
| 静态风险分级 | `tools.toml` 声明 `low/medium/high`，模型输出无法自降 |
| 强类型入参 | 由声明式参数 schema 动态生成 Pydantic `extra="forbid"` 模型 |
| 字段级 diff | `diff.py` 从后端读当前态生成前后差异与中文摘要；提案 HMAC 签名 |
| 读不到就不给写 | `read_state()` 失败即拒绝提案，绝不盲写 |
| 人在回路 | 中风险需确认短语 + 一次性 token；高危需**带外 PIN**（不经对话上下文、不写入审计正文） |
| 可回滚 | 变更前完整快照 + 回读一致性校验；撤销本身也入链 |
| 防篡改审计 | HMAC 哈希链 + SQLite 触发器禁 UPDATE/DELETE + 只追加 `anchors.jsonl`；三方绑定（原始指令哈希 / 解析意图哈希 / 批准载荷哈希） |

## 三种接入形态

1. **本地服务（语言无关）**：`python -m agent_guard.cli serve` 仅绑定 `127.0.0.1:8710`，提供 `/propose`、`/approve`、`/execute`、`/undo`、`/audit/verify`、`/tools/schema`。
2. **MCP 代理（一行包住现有 MCP server）**：
   ```bash
   python -m agent_guard.cli mcp -- <your-mcp-server> [args...]
   ```
   拦截所有 `tools/call`，返回带前后差异的签名提案而不执行；`tools/list` 自动附加静态风险标注。人核对后在独立确认面执行 `approve` + `execute`。
3. **CLI**：`propose / approve / execute / undo / verify / inspect`，适合脚本与自动化。

## 适配器契约（社区扩展点）

实现 `BaseAdapter` 的三个方法即可接入任意系统（约 30 行）：

```python
class BaseAdapter:
    def capabilities(self) -> list[str]: ...
    def read_state(self, resource: str) -> dict[str, Any]: ...
    def apply(self, tool: str, params: dict[str, Any]) -> dict[str, Any]: ...
    def restore(self, state: dict[str, Any]) -> dict[str, Any]: ...  # 可选覆盖
```

内置 `MockAdapter`（零依赖演示）与 `RestAdapter`（`GET /resources/{resource}`、`POST /actions/{tool}`、`PUT /resources/{resource}`）。

## 安全边界

- 仅绑定 `127.0.0.1`；`guard.db`、`.guard_key`、`.service_token`、`anchors.jsonl` 为私有文件，不与 LLM 宿主共享。
- **本地确认面边界**（`serve`）：只接受本机 Host（`127.0.0.1` / `localhost` / `[::1]`），拒绝任何带 `Origin` 或非 `none` 的 `Sec-Fetch-Site` 的浏览器请求（防 DNS rebinding 与本地网页 CSRF）；除 `/healthz` 外所有接口必须携带 `X-Guard-Token`，令牌首次启动随机生成并写入 guard-dir 下 `0600` 的 `.service_token`，由 CLI 或独立人类确认面读取：

  ```bash
  python -m agent_guard.cli serve          # 启动后打印令牌文件路径
  export GUARD_TOKEN="$(cat ~/.agent-guard/.service_token)"
  curl -s -X POST http://127.0.0.1:8710/propose \
    -H "X-Guard-Token: $GUARD_TOKEN" -H "Content-Type: application/json" \
    -d '{"tool":"feature_toggle.set","params":{"resource":"demo/feature_a","enabled":true}}'
  ```

  AI 宿主 / MCP 代理侧不持有该令牌：它们只能经 `propose` 产出待确认提案，批准与执行必须由人类确认面完成。
- `confirm_token` 与带外 PIN 只交付人类确认面，**不得进入 LLM 上下文**。
- 只追加锚文件需自行复制到外部 WORM / 对象锁存储，才能形成跨主机不可抵赖证据。
- 高危工具默认不可撤销（`undoable=false`），撤销仅适用于快照覆盖的中风险写操作。

许可：Apache-2.0（见 `LICENSE`）。
