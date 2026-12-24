# LazyBot Agent

[LazyBot](../../README.md) 的服务器端插件，运行在 MCDR 上。它连接 [lazybot_hub](../lazybot_hub/README.md)，上报服务器状态，并执行 hub 发来的查询。

每个 MCDR 实例安装一份，包括包装 Velocity 的实例。

## 环境要求

- Python ≥ 3.11
- MCDR ≥ 2.14.0
- aiohttp ≥ 3.12，< 4
- 后端服务器：Minecraft ≥ 1.15

agent 可以在没有 Carpet 的服务器上运行，但部分查询会不可用，详见 [lazybot_query](../lazybot_query/README.md)。

## 配置

配置文件是 `config/lazybot_agent/config.json`，只有一项：

```json
{"join": "lazybot://192.168.1.10:5801/survival#<token>"}
```

`join` 是接入串，从 hub 的 `config/lazybot_hub/join.json` 中复制。修改后重载：

```text
!!MCDR plugin reload lazybot_agent
```

完整的安装步骤见[仓库首页](../../README.md#安装)。

连接断开后，agent 会自动重连，间隔从 1 秒逐渐增加到 30 秒。hub 重启后不需要重载 agent。

## 命令白名单

agent 只执行以下命令，而且必须完全一致：

```text
list
tick query
tick rate
script run map(player('all'),str('%s:%s',_~'name',_~'player_type'))
script run t=last_tick_times();str('%.2f %.2f',reduce(t,_a+_,0)/100,sort(t):94)
```

它们都只读取信息，不会修改世界或服务器设置。白名单写在 `console.py` 中，没有配置项：这样即使 hub 被入侵，也无法放宽限制。

在 Velocity 等代理端上，agent 不执行任何命令，只上报进程状态、运行时长和内存。它根据 MCDR 配置中的 `handler` 判断是否为代理端，支持 `velocity_handler`、`bungeecord_handler` 和 `waterfall_handler`。

## 控制台中的额外输出

agent 通过控制台执行查询，因此每次查询的结果都会出现在 MCDR 控制台中，这是正常现象。

每条查询之后，agent 还会执行一条 `data get storage lazybot:end_…`，用来判断输出何时结束。agent 会在 MCDR 控制台中隐藏它的结果，但 Minecraft 自己的日志文件里仍然能看到。

## 常见问题

**提示 `Missing or invalid join in config.json`**

还没有填写接入串，或复制不完整。接入串以 `lazybot://` 开头，`#` 后面的 token 也要一起复制。

**提示 `Hub refused connection: HTTP 401`**

hub 不认识这个 token。它可能已经更换，请重新复制接入串并重载。

**提示 `Hub connection failed`**

无法连接到 hub。请依次检查：

1. BotQraft 是否正在运行，hub 是否已加载；
2. 接入串中的地址和端口能否从这台机器访问；
3. agent 与 hub 不在同一台机器时，hub 的 `host` 是否仍是 `127.0.0.1`。

**Velocity 在 QQ 中显示为普通服务器**

请检查 MCDR 配置中的 `handler` 是否为 `velocity_handler`。
