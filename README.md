# Minecraft 服务器状态查询工具

一个纯 Python 标准库实现的 Minecraft Java 版服务器状态查询工具，包含自研 DNS 解析（A / AAAA / SRV / CNAME 追踪）、服务器状态 Ping 核心模块，以及一个异步 Web 面板。无需安装任何第三方依赖。

## 项目结构

```
.
├── mcpinger.py            # Minecraft 服务器 Ping 核心模块（含异常体系）
├── dns.py                 # DNS 查询模块（SRV 解析、CNAME 追踪、LRU/TTL 缓存）
├── web.py                 # 异步 Web 服务入口（asyncio + 线程池连接池）
├── static/
│   ├── mcpingweb.css      # 前端样式
│   └── mcpingweb.js       # 前端逻辑（IndexedDB 本地存储、自动刷新、MOTD 渲染）
├── templates/
│   └── index.html         # 前端页面模板
├── test/
│   ├── test.py            # 模拟 Minecraft 服务器（双栈，供本地测试）
│   ├── test.conf          # 模拟器配置文件（键值对格式）
│   └── test copy.json     # 服务器状态响应 JSON 示例
├── dns_servers.txt        # （可选）自定义 DNS 服务器列表，不存在时使用内置默认值
└── readme.md
```

## 功能特性

- **SRV 记录解析** —— 自动查询 `_minecraft._tcp.<域名>`，按 RFC 2782 先选最小优先级、再按权重随机；输入为 IP 时自动跳过 SRV
- **完整的 Status 协议** —— 握手 → Status Request → Status Response → 可选 Ping/Pong 延迟测量
- **重试机制** —— `retries` + `retry_delay` 控制连接重试；Ping 测量失败不影响查询结果
- **IPv4 / IPv6 双栈** —— 通过 `socket.create_connection` 自动尝试所有解析出的地址
- **聊天组件（MOTD）解析** —— 递归解析 `text` / `translate`(含 `with`) / `extra` / `keybind` / `score` / `selector`，并清理 `§` 颜色与格式代码
- **Forge / Fabric 模组信息** —— 处理 `forgeData.d` 压缩字段（还原原始字节并输出 Base64），并解析出 mod 列表（`modid` + `version`）；`modinfo` 原样保留
- **并发批量查询** —— `MinecraftPinger.query_multiple()` 生成器按完成顺序流式返回；Web 侧另有 asyncio + 线程池连接池
- **DNS 缓存** —— 线程安全的 LRU 缓存，按记录 TTL 过期；支持跨查询复用同一个 `DNSQuery` 实例
- **Web 面板** —— 响应式页面，服务器列表 / 图标 / 历史数据存于浏览器 IndexedDB，支持自动刷新与颜色渲染
- **统计与运维接口** —— `/stats`、`/health`、`/clear-cache`、`/reload`

## 快速开始

### 环境要求

- Python 3.9+（代码使用了 `tuple[int, int]` 等内置泛型语法）
- 仅使用标准库，无需 `pip install`

### 基本使用示例

```python
from mcpinger import MinecraftPinger

# 查询服务器
pinger = MinecraftPinger("mc.hypixel.net", timeout=5.0)
result = pinger.query()

if result["success"]:
    print(f"版本: {result['version_name']} (协议 {result['protocol']})")
    print(f"玩家: {result['online_players']}/{result['max_players']}")
    print(f"延迟: {result.get('ping', 'N/A')} ms")
    print(f"MOTD: {result['description']}")
else:
    print(f"查询失败: {result['error']}")
```

也可以直接运行模块自带的示例：

```bash
python mcpinger.py
```

### 启动 Web 服务

```bash
python web.py                        # 默认 0.0.0.0:5000
python web.py --host 127.0.0.1 --port 8080 --workers 50
python web.py --no-cache             # 禁用结果缓存
```

启动后访问 `http://localhost:5000` 使用 Web 界面。

可用命令行参数：`--host`、`--port`、`--workers`、`--no-cache`、`--static-dir`、`--template-dir`。

### 本地模拟服务器（测试用）

```bash
python test/test.py                    # 默认读取同目录下的 test.conf
python test/test.py test/test.conf     # 指定配置文件
python test/test.py -h                 # 查看用法
```

模拟器默认监听 `0.0.0.0:25565`（同时监听 IPv4 / IPv6），并会监控配置文件改动自动热更新响应内容。

## API 文档

### MinecraftPinger（mcpinger.py）

```python
MinecraftPinger(
    host: str,                              # 服务器地址（IP 或域名）
    port: int = 25565,                      # 端口
    protocol_version: int = 775,            # 握手协议号，默认 775（对应 26.1 客户端抓包）
    timeout: float = 5.0,                   # 连接 / 读取超时（秒）
    retries: int = 2,                       # 连接失败重试次数（不含首次尝试）
    retry_delay: float = 1.0,               # 重试间隔（秒）
    enable_ping: bool = True,               # 是否执行 Ping/Pong 延迟测量
    dns_query: Optional[DNSQuery] = None,   # 可复用的 DNSQuery 实例，None 时自动创建
    enable_srv: bool = True,                # 是否启用 SRV 记录解析
    force_srv: bool = False                 # 强制 SRV 解析（不回退到直连域名）
)
```

#### 方法

| 方法 | 说明 |
|------|------|
| `query()` | 执行完整查询，返回结果字典（失败同样返回字典，`success` 为 `False`） |
| `query_simple()` | 简化查询，成功返回结果字典，失败返回 `None` |
| `get_status_string()` | 返回单行状态字符串（版本 \| 人数 \| 延迟 \| MOTD 首行） |
| `MinecraftPinger.query_multiple(...)` | 静态生成器：并发批量查询，每完成一个立即 `yield` |

#### `query_multiple` 批量查询

```python
MinecraftPinger.query_multiple(
    servers: List[Dict[str, Any]],   # 每项至少含 host，可含 port / protocol_version / id
    max_workers: int = 10,           # 最大并发线程数
    timeout: float = 5.0,
    retries: int = 2,
    enable_ping: bool = True,
    dns_servers: Optional[List[str]] = None   # 自定义 DNS 列表，None 使用默认
) -> Generator[Dict[str, Any], None, None]
```

```python
from mcpinger import MinecraftPinger

servers = [
    {"host": "mc.hypixel.net", "id": "Hypixel"},
    {"host": "play.example.com", "port": 25565},
]

for done in MinecraftPinger.query_multiple(servers, max_workers=5):
    print(done["identifier"], done["result"]["success"])
```

每个 `yield` 项的结构：

```python
{
    "status": 1,              # 1 表示该服务器查询已完成
    "host": "原始 host",
    "port": 25565,            # 原始端口
    "identifier": "Hypixel",  # 调用者传入的 id，未传则为整个原始 dict
    "result": { ... }         # query() 的返回结构
}
```

#### `query()` 返回结构

成功时：

```python
{
    "success": True,
    "version_name": "1.21",
    "protocol": 775,
    "online_players": 42,
    "max_players": 100,
    "player_sample": [                       # 玩家采样列表（dict 列表）
        {"name": "Player1", "id": "uuid"},
    ],
    "description": "Welcome to the server",  # 解析后的纯文本 MOTD
    "description_raw": {"text": "Welcome..."},  # 原始聊天组件（字符串或对象）
    "favicon": "data:image/png;base64,...",
    "mod_info": None,                        # modinfo / forgeData 的解析结果
    "ping": 42,                              # 毫秒；仅 enable_ping=True 且测量成功时存在
    "resolved_host": "mc.hypixel.net",       # SRV 解析后的实际连接地址
    "resolved_port": 25565,
    "original_host": "mc.hypixel.net"        # 用户原始输入
}
```

失败时：

```python
{
    "success": False,
    "error": "连接失败: ...",   # 或 "协议错误: ..." / "未预期的错误: ..."
    "host": "mc.hypixel.net",
    "port": 25565
}
```

说明：

- `player_sample` 中每一项都是 `{"name": str, "id": str}`，不是纯字符串列表
- 若服务端返回 `forgeData`，其 `d` 字段会被还原为原始字节并生成 `d_base64`，同时附带解析出的 `mods` 列表（`[{"modid": ..., "version": ...}]`，无法解析时仅记录 debug 日志）
- 若服务端返回 `modinfo`（Fabric 等），则原样保留
- `ping` 测量失败不会导致查询失败，仅写入 debug 日志，此时结果中不含 `ping` 键

### DNSQuery（dns.py）

```python
DNSQuery(
    dns_servers: Optional[List[str]] = None,  # 不传则读 dns_servers.txt，再回退到内置默认值
    timeout: float = 5.0,                     # 单次查询超时（秒）
    max_retries: int = 3,                     # 最大重试次数
    cache_size: int = 128,                    # 缓存最大条目数
    cache_ttl: int = 300,                     # 缓存默认 TTL（秒）
    max_cname_depth: int = 10                 # CNAME 追踪最大深度（防循环）
)
```

内置默认 DNS 服务器（`DNSQuery.DEFAULT_DNS`）：`8.8.8.8`、`1.1.1.1`、`114.114.114.114`。

#### 记录类型常量

| 常量 | 值 | 说明 |
|------|-----|------|
| `TYPE_A` | 1 | IPv4 地址 |
| `TYPE_NS` | 2 | 名称服务器 |
| `TYPE_CNAME` | 5 | 别名记录 |
| `TYPE_SOA` | 6 | 权威域起始记录 |
| `TYPE_PTR` | 12 | 反向解析 |
| `TYPE_MX` | 15 | 邮件交换记录 |
| `TYPE_TXT` | 16 | 文本记录 |
| `TYPE_AAAA` | 28 | IPv6 地址 |
| `TYPE_SRV` | 33 | 服务记录 |

#### 主要方法

| 方法 | 返回 | 说明 |
|------|------|------|
| `query(domain, record_type=TYPE_SRV, use_cache=True)` | `List[DNSRecord]` | 通用查询，自动追踪 CNAME 链，返回全部相关记录 |
| `query_srv(domain, use_cache=True)` | `List[DNSRecord]` | 查询 SRV 记录 |
| `query_a(domain, use_cache=True)` | `List[DNSRecord]` | 查询 A 记录 |
| `query_aaaa(domain, use_cache=True)` | `List[DNSRecord]` | 查询 AAAA 记录 |
| `query_any(domain, record_type, use_cache=True)` | `List[DNSRecord]` | `query()` 的别名（兼容旧代码） |
| `query_with_cname_info(domain, record_type=TYPE_A)` | `dict` | 返回 `{"final_domain", "cname_chain", "records"}`，不走缓存 |
| `query_batch(domains, record_type=TYPE_SRV, max_workers=10)` | `Dict[str, List[DNSRecord]]` | 线程池批量查询，失败的域名返回空列表 |
| `get_stats()` | `dict` | 缓存命中/未命中、失败次数、缓存容量、DNS 列表、超时等 |
| `clear_cache()` / `close()` | - | 清空缓存 |

#### 相关数据结构

- `DNSRecord(name, type, ttl, data)` —— 通用记录；`type_name` 可读类型名，SRV 记录时 `data` 为 `SRVRecord`
- `SRVRecord(priority, weight, port, target)` —— SRV 记录数据
- `DNSCache(maxsize=128, default_ttl=300)` —— 线程安全 LRU + TTL 缓存

#### 其他辅助类

- `MinecraftServerResolver(dns_query=None, force_srv=False)`
  - `resolve_server(domain, force_srv=None)` → `(host, port)` 或 `(None, None)`
  - `resolve_server_detailed(domain, force_srv=None)` → 详细解析结果，含 SRV 加权选择与 IP 直连判断
- `DNSBenchmark(domains=None)` —— `benchmark(dns_servers)` 对比多个 DNS 服务器的查询性能

## Web 服务（web.py）

使用 `asyncio.start_server` 自行实现 HTTP 处理；模板与小于 1MB 的静态文件启动时预加载进内存。

### HTTP 接口

| 方法与路径 | 参数 | 说明 |
|------------|------|------|
| `GET /` | - | 返回前端页面 |
| `GET /query` | `host`、`port`（默认 25565） | 查询单个服务器，返回 `query()` 的结果 JSON |
| `GET /batch` | `hosts=host1,port1;host2,port2` | 批量查询（分号分隔多个服务器，端口可省略） |
| `POST /batch` | JSON：`{"servers": [{"host": "...", "port": 25565}]}` | 批量查询；请求体上限 1MB，单次最多 1000 个服务器 |
| `GET /stats` | - | 查询统计（缓存命中率、DNS 缓存统计、运行时长等） |
| `GET /health` | - | 健康检查（版本、时间戳与统计信息） |
| `GET /clear-cache` | 可选 `host`、`port` | 清理结果缓存与 DNS 缓存 |
| `GET /reload` | - | 重新加载模板与静态文件（前端热更新） |
| `GET /static/...` | - | 静态资源（带路径穿越校验） |

批量接口返回结构：

```python
{
    "success": True,
    "total": 2,
    "time": "0.52s",
    "results": [ { ...query() 结果... }, ... ]
}
```

### Web 配置

配置文件位于 `web.py` 的 `Config` 类：

```python
class Config:
    HOST = '0.0.0.0'                 # 监听地址
    PORT = 5000                      # 监听端口
    MAX_WORKERS = 50                 # 线程池 / 并发上限
    QUERY_TIMEOUT = 10.0             # 单次查询超时（秒）
    APP_VERSION = "2.0.0"
    CACHE_TTL = 60                   # 服务器结果缓存时间（秒）
    DNS_CACHE_SIZE = 256             # DNS 缓存条目数
    DNS_CACHE_TTL = 300              # DNS 缓存 TTL（秒）
    MAX_STATIC_FILE_SIZE = 1024 * 1024   # 预加载到内存的静态文件大小上限（1MB）
```

### 连接池 AsyncMinecraftPingerPool

- 内部用一个全局 `DNSQuery` 实例（缓存 256 条、TTL 300 秒）复用 DNS 查询结果
- `query_single(host, port)`：先查结果缓存（默认 60 秒），未命中时通过 `ThreadPoolExecutor` + `asyncio.Semaphore` 限流执行同步查询
- `query_batch(servers)`：按 `host:port` 去重后并发查询
- `clear_cache(host=None, port=None)`：支持全量清理或按 host / host+port 精确清理
- `get_stats()`：总查询数、缓存命中/未命中、缓存命中率、DNS 缓存容量与命中率
- `shutdown()`：关闭线程池

### 前端

- `templates/index.html`：页面骨架，引入 `/static/mcpingweb.css` 与 `/static/mcpingweb.js`
- `static/mcpingweb.js`：服务器列表管理、调用 `/query`、使用 IndexedDB（`servers` / `favicons` / `server_history` 三个对象仓库）缓存服务器信息与历史数据、MOTD 颜色渲染、自动刷新

## 配置

### DNS 服务器配置

`dns.py` 初始化时会尝试读取项目根目录下的 `dns_servers.txt`，文件格式为每行一个 DNS 服务器地址（支持 IPv4 与 IPv6，`#` 开头的行为注释）：

```txt
# 每行一个 DNS 服务器
8.8.8.8
8.8.4.4
1.1.1.1
114.114.114.114
2400:3200::1
```

若该文件不存在或内容为空，则自动回退到内置默认值 `8.8.8.8`、`1.1.1.1`、`114.114.114.114`。

也可以在代码中直接指定：

```python
from dns import DNSQuery

dns = DNSQuery(dns_servers=['1.1.1.1', '9.9.9.9'])
```

### 模拟服务器配置（test/test.conf）

`test/test.py` 使用键值对格式的配置文件，支持的键：

```conf
# 每行一个配置项，格式：键=值
version=purpur 1.20.6        # 版本名称
online=3                     # 当前在线人数
max=2026                     # 最大玩家数
players=y4vyq                # 可重复出现；格式 name,uuid（uuid 可省略）
players=caixukun
motd=第一行\n第二行           # 支持 \n 换行
favicon=data:image/png;base64,...
```

`test/test copy.json` 是一份完整的服务器状态响应 JSON 示例，可用于对照字段结构。

## 服务器状态响应字段说明

以下为服务端原始 Status 响应 JSON 的常见字段（`query()` 会将其规范化到结果字典中）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `version` | `object` | 版本信息对象 |
| `version.name` | `string` | 版本名称，如 `"1.20.4"`、`"Velocity 1.7.2-26.1.2"` |
| `version.protocol` | `integer` | 协议号，如 `765`、`775` |
| `players` | `object` | 玩家信息对象 |
| `players.online` | `integer` | 当前在线人数 |
| `players.max` | `integer` | 最大玩家容量 |
| `players.sample` | `array` | 在线玩家采样列表 |
| `players.sample[].name` | `string` | 玩家游戏名 |
| `players.sample[].id` | `string` (UUID) | 玩家唯一标识符 |
| `description` | `string` / `object` | 服务器 MOTD（支持 JSON 聊天组件格式） |
| `favicon` | `string` (Base64) | 服务器图标（`data:image/png;base64,...`） |
| `modinfo` | `object` | Fabric 等模组加载器的模组信息 |
| `forgeData` | `object` | Forge 模组数据，其中 `d` 为压缩字符串（会被解码为 `d_base64` 与 `mods`） |

## 高级用法

### 自定义 DNS 查询

```python
from dns import DNSQuery
from mcpinger import MinecraftPinger

dns = DNSQuery(dns_servers=['1.1.1.1', '9.9.9.9'])
pinger = MinecraftPinger("mc.example.com", dns_query=dns)
result = pinger.query()
```

复用同一个 `DNSQuery` 实例可以让多次查询共享 DNS 缓存。

### SRV 强制解析

```python
pinger = MinecraftPinger("play.example.com", force_srv=True)
```

`force_srv=True` 时若未解析到 SRV 记录会记录警告日志，而不是静默回退。

### 并发批量查询（流式返回）

```python
from mcpinger import MinecraftPinger

servers = [
    {"host": "mc.hypixel.net", "id": "Hypixel"},
    {"host": "play.minemen.club", "id": "Minemen"},
    {"host": "us.mineplex.com", "id": "Mineplex"},
]

for done in MinecraftPinger.query_multiple(servers, max_workers=5):
    res = done["result"]
    if res["success"]:
        print(f"{done['identifier']}: {res['version_name']} | {res['online_players']}/{res['max_players']} | {res.get('ping', '?')}ms")
    else:
        print(f"{done['identifier']}: {res.get('error', 'unknown error')}")
```

### 批量 DNS 查询

```python
from dns import DNSQuery

dns = DNSQuery()
results = dns.query_batch(
    ["google.com", "github.com", "minecraft.net"],
    record_type=DNSQuery.TYPE_A
)

for domain, records in results.items():
    for record in records:
        print(f"{domain} -> {record.data}")
```

## 性能与优化

- **DNS 缓存**：线程安全 LRU（默认 128 条），按记录自身 TTL 过期（默认上限 300 秒）
- **连接复用**：支持跨查询复用同一个 `DNSQuery` 实例
- **并发查询**：`MinecraftPinger.query_multiple()` 使用线程池 + `Queue` 按完成顺序返回；DNS 侧 `query_batch()` 同样使用线程池
- **Web 限流与缓存**：`asyncio.Semaphore` 限制并发（默认 50），服务器结果默认缓存 60 秒
- **Socket 优化**：启用 `TCP_NODELAY` 降低延迟、启用 `SO_KEEPALIVE` 避免空闲断开
- **延迟计算**：使用 `time.perf_counter()`，不受系统时间调整影响
- **响应防护**：JSON 响应与数据包长度均有上限校验（`MAX_JSON_SIZE = 1MB`）

## 错误处理

`mcpinger.py` 中定义了一套异常体系：

| 异常类型 | 说明 | 附加信息 |
|----------|------|----------|
| `MinecraftPingerError` | 所有自定义异常的基类 | `message`、`details`、`to_dict()` |
| `ConnectionError` | 连接失败（超时、拒绝连接、对端关闭、读写失败等） | `host`、`port`、`stage`、`cause`、`target`、`is_timeout` |
| `ProtocolError` | 协议解析错误（VarInt 非法、包长度非法、数据不完整、JSON 解析失败等） | `stage`、`packet_id`、`raw_data`、`truncated_data` |

说明：

- 三个类都继承自 `MinecraftPingerError`，构造时均兼容 `raise X("消息")` 的简单写法
- `MinecraftPingerError(message="", details=None)`：`details` 为可选的上下文字典；当 `details` 非空时，`str(e)` 会自动附带 `key=value` 形式的上下文
- 所有异常都提供 `to_dict()`，返回 `{"type", "message", "details"}`，便于写入日志或通过 JSON 接口返回
- `ConnectionError` 可选关键字参数：`host`、`port`、`stage`（如 `connect` / `send` / `recv`）、`cause`（底层 socket 异常）；`is_timeout` 在 `cause` 为超时异常、或消息中包含 `超时`/`timeout` 时返回 `True`
- `ProtocolError` 可选关键字参数：`stage`（如 `varint` / `packet` / `json` / `ping` / `resource`）、`packet_id`（会自动格式化为 `0xNN`）、`raw_data`（字节或字符串，字节会生成前 32 字节十六进制预览并附带 `raw_size`）；`truncated_data` 返回截断后的原始字节
- 在 `query()` 中这些异常会被捕获并转换为 `{"success": False, "error": ...}` 结果字典，不会向外抛出
- 注意：`mcpinger.ConnectionError` 会遮蔽 Python 内置的 `ConnectionError`，导入时请注意区分

自定义异常示例：

```python
from mcpinger import ConnectionError, ProtocolError, MinecraftPingerError

raise ConnectionError("连接被拒绝", host="1.2.3.4", port=25565, stage="connect")
raise ProtocolError("VarInt too large", stage="varint", raw_data=b"\xff\xff\xff\xff\xff")
raise MinecraftPingerError("未知错误", details={"attempt": 3})

try:
    ...
except MinecraftPingerError as e:
    print(e.to_dict())
```

## 注意事项

1. **协议版本**：默认使用 `775`（26.1 客户端抓包），查询旧版本服务器时可能需要调整 `protocol_version`
2. **防火墙**：确保目标服务器端口（默认 25565）可访问，且本机允许出站 TCP
3. **SRV 解析**：仅对域名生效，IP 地址会直接连接
4. **Web 面板**：当前实现较为精简，不建议直接部署到公网，建议放在反向代理之后
5. **批量接口**：`POST /batch` 单次最多 1000 个服务器，请求体上限 1MB

## License

MIT License

## 贡献

欢迎提交 Issue 和 Pull Request。
