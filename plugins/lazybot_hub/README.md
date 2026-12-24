# LazyBot Hub

[LazyBot](../../README.md) 的连接中心，运行在 BotQraft 上。它等待各服的 [lazybot_agent](../lazybot_agent/README.md) 连接，并让其他 BotQraft 插件能够查询这些服务器。

hub 本身不提供 QQ 命令，命令由 [lazybot_query](../lazybot_query/README.md) 提供。

安装步骤见[仓库首页](../../README.md#安装)。

## 配置

配置文件是 `config/lazybot_hub/config.json`，首次加载时自动生成：

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `host` | `127.0.0.1` | 监听地址。有 agent 在其他机器上时，改为内网 IP 或 `0.0.0.0` |
| `port` | `5801` | 监听端口 |
| `public_host` | `127.0.0.1` | 写入接入串的地址，即 agent 连接 hub 时使用的地址，不含端口 |
| `servers` | `[]` | 服务器名列表。QQ 回复按这个顺序显示各服 |

修改后，在 BotQraft 控制台重载：

```text
/botqraft plugin reload lazybot_hub
```

## 接入串

每次加载时，hub 会按 `servers` 更新 `config/lazybot_hub/join.json`，每台服务器对应一个接入串：

```json
{
  "survival": "lazybot://192.168.1.10:5801/survival#<token>"
}
```

将接入串填入该服 agent 的配置，就完成了接入。hub 根据 token 识别服务器，因此每台服务器要使用各自的接入串。

| 想做的事 | 操作 |
| --- | --- |
| 添加服务器 | 在 `servers` 中添加名称，重载 hub，再将新接入串填入 agent |
| 移除服务器 | 从 `servers` 中删除名称，重载 hub。它的 token 会一并删除 |
| 更换 token | 删除 `join.json` 中对应的一项，重载 hub，再更新 agent |
| 重命名服务器 | 相当于移除后重新添加，需要更新 agent |
| 修改 `port` 或 `public_host` | 重载 hub，再更新受影响的 agent。已有的 token 不变 |

## 常见问题

**日志出现 `Failed to bind`**

端口已被占用，或 `host` 不是本机地址。此时 hub 没有监听，所有服务器都会显示离线。修正配置后重载 hub。

**日志出现 `Refused unauthorized agent`**

agent 使用的 token 不在 `join.json` 中。请重新复制该服的接入串。

**日志反复出现 `Replaced connection`**

很可能有两个 MCDR 实例使用了同一个接入串，例如复制服务器目录时连同配置一起复制了。请为它们分别配置接入串。

**提示 `Invalid join.json`**

`join.json` 的内容有误，hub 不会自动覆盖它。请修复文件；也可以删除它后重载，但这样会更换所有 token，每个 agent 都需要更新。

## 供其他插件调用

在插件元数据的 `dependencies` 中声明 `lazybot_hub`，然后导入：

```python
import lazybot_hub
from lazybot_hub import RequestError


async def show_status(source):
    for server in lazybot_hub.servers():
        try:
            process = await server.status()
        except RequestError as error:
            source.reply(f'{server.name}: {error.code}')
        else:
            source.reply(f'{server.name}: {process.uptime:.0f} s')
```

`execute()` 和 `status()` 必须在 BotQraft 的异步执行器中等待。在命令回调中，请使用 `server.schedule_task(show_status(source))`，其中 `server` 是 `on_load` 收到的插件接口。

`lazybot_hub.servers()` 按配置顺序返回所有服务器，包括从未连接过的。每台服务器提供：

| 成员 | 说明 |
| --- | --- |
| `name` | 配置中的服务器名 |
| `connected` | agent 当前是否已连接 |
| `state` | `'stopped'`、`'starting'` 或 `'running'`。从未上报时为 `None` |
| `version` | Minecraft 版本。未知、服务端已停止或服务器是代理端时为 `None` |
| `proxy` | 是否为 Velocity 等代理端。从未上报时为 `False` |
| `await execute(command)` | 执行一条查询命令，返回输出行的列表 |
| `await status()` | 返回 `ProcessStatus`，包含 `uptime`（秒）和 `memory`（字节） |

agent 断开后，`state`、`version` 和 `proxy` 保留最后一次上报的值，请先检查 `connected`。

`execute()` 只接受 [agent 白名单](../lazybot_agent/README.md#命令白名单)中的命令。返回的内容可能混有同一时间的其他日志，解析时请匹配整行。

请求失败时抛出 `RequestError`，原因在 `code` 中：

| `code` | 含义 |
| --- | --- |
| `disconnected` | agent 未连接，或在等待期间断开 |
| `server_not_ready` | 服务端没有运行，或尚未启动完成 |
| `command_denied` | 命令不在白名单中，或目标是代理端 |
| `timeout` | 没有在时限内得到结果 |
| `busy` | 先前的命令超时后，服务端仍未恢复响应 |
