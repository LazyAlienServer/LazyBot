# LazyBot

在 QQ 里查询 Minecraft 群组服的在线玩家、运行状态和 MSPT。

LazyBot 是一组插件，适用于由 [MCDReforged](https://github.com/MCDReforged/MCDReforged)（MCDR）包装的 Velocity 和 Fabric 服务器，QQ 机器人一侧基于 [BotQraft](https://github.com/tanhHeng/BotQraftReforged)。

| 命令 | 作用 |
| --- | --- |
| `/list` | 查看各服在线玩家和 Carpet 假人 |
| `/status` | 查看各服是否在线，以及版本、运行时长、内存和人数 |
| `/mspt` | 查看各服 MSPT 和估算的 TPS |

`/list` 的回复是这样的 Markdown 消息：

```markdown
**全服：玩家 2，假人 1**

**生存**
> 玩家 1：Steve
> 假人 1：BotOne

**创造**
> 玩家 1：Alex
```

## 工作方式

```mermaid
flowchart LR
  QQ[QQ] --> Q[lazybot_query]
  subgraph BotQraft
    Q --> H[lazybot_hub]
  end
  A1[lazybot_agent] -->|WebSocket| H
  A2[lazybot_agent] -->|WebSocket| H
  subgraph MCDR
    A1 <-->|控制台| S1[Fabric]
    A2 <-->|仅进程状态| S2[Velocity]
  end
```

| 插件 | 安装位置 | 职责 |
| --- | --- | --- |
| [lazybot_hub](plugins/lazybot_hub/README.md) | BotQraft | 等待各服连接，转发查询 |
| [lazybot_query](plugins/lazybot_query/README.md) | BotQraft | 提供 QQ 命令，解析结果并回复 |
| [lazybot_agent](plugins/lazybot_agent/README.md) | 每个 MCDR 实例 | 连接 hub，执行查询，上报状态 |

各服主动连接 hub，因此只有 hub 需要开放一个端口。LazyBot 不使用 RCON。

## 环境要求

- Python ≥ 3.11
- BotQraft ≥ 0.1.0
- MCDR ≥ 2.14.0
- 后端服务器：Minecraft ≥ 1.15
- [Carpet](https://github.com/gnembon/fabric-carpet)：`/list` 需要它，Minecraft 1.20.3 之前的 `/mspt` 也需要它

目前只在 Minecraft 1.20.1 和 Velocity 上实测过，其他版本尚未验证。

## 安装

### 1. 下载插件

从 [Releases](https://github.com/LazyAlienServer/LazyBot/releases/latest) 下载三个插件包：

- `LazyBotHub-*.botqraft`
- `LazyBotQuery-*.botqraft`
- `LazyBotAgent-*.mcdr`

### 2. 安装 hub 和查询插件

将 `LazyBotHub-*.botqraft` 和 `LazyBotQuery-*.botqraft` 放入 BotQraft 实例的 `plugins/`，然后启动 BotQraft。

编辑首次加载时生成的 `config/lazybot_hub/config.json`，填写服务器名：

```json
{
  "host": "0.0.0.0",
  "port": 5801,
  "public_host": "192.168.1.10",
  "servers": ["代理", "生存", "创造"]
}
```

`public_host` 是各服连接 hub 时使用的地址。如果 BotQraft 和所有服务器在同一台机器上，`host` 和 `public_host` 保留默认的 `127.0.0.1` 即可。

在 BotQraft 控制台重载 hub：

```text
/botqraft plugin reload lazybot_hub
```

hub 会为每台服务器生成一个接入串，保存在 `config/lazybot_hub/join.json`。

### 3. 在每台服务器上安装 agent

以下步骤对每个后端各做一次。Velocity 也由 MCDR 包装时，同样可以安装。

1. 在 MCDR 使用的 Python 环境中安装依赖：

   ```shell
   python -m pip install "aiohttp>=3.12,<4"
   ```

2. 将 `LazyBotAgent-*.mcdr` 放入 MCDR 的 `plugins/`，然后加载插件。
3. 将 `join.json` 中该服的接入串复制到 `config/lazybot_agent/config.json`：

   ```json
   {"join": "lazybot://192.168.1.10:5801/%E7%94%9F%E5%AD%98#<token>"}
   ```

4. 在 MCDR 控制台重载 agent：

   ```text
   !!MCDR plugin reload lazybot_agent
   ```

控制台出现 `Connected to LazyBot Hub` 就说明接上了。现在去 QQ 里发一条 `/status` 试试吧。

## 安全

- 接入串包含 token，请像密码一样保管，不要发到群里。
- 连接**没有加密**。hub 的端口只应对内网开放；服务器分布在公网时，请通过 WireGuard 或 Tailscale 等加密网络连接。
- agent 只执行代码中写定的几条查询命令。即使 hub 被入侵，对方也不能借 agent 执行其他控制台命令。
- 所有能向机器人发消息的人都可以使用查询命令，目前没有权限设置。

## 开发

测试需要 `botqraft`、`mcdreforged`、`aiohttp`、`pytest` 和 `pytest-asyncio`：

```shell
python -m pip install botqraft mcdreforged "aiohttp>=3.12,<4" pytest pytest-asyncio
python -m pytest
```

将三个插件打包到 `dist/`：

```shell
python pack.py
```

想编写自己的 BotQraft 插件来查询服务器？请看 [lazybot_hub 的接口说明](plugins/lazybot_hub/README.md#供其他插件调用)。

## 许可证

[LGPL-3.0-only](LICENSE)
