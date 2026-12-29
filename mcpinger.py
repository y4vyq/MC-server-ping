import socket
import json
import struct
from io import BytesIO
from io import StringIO
from typing import Optional, Dict, Any, List, Union, Generator
import time
import random
from contextlib import contextmanager
import logging
import ipaddress
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
import base64

from dns import DNSQuery

logger = logging.getLogger(__name__)


class MinecraftPingerError(Exception):
    """
    Minecraft Pinger 基础异常类

    所有自定义异常（连接异常、协议解析异常等）的基类，
    统一保存错误消息与附加的上下文字典，便于日志记录与错误上报。
    """

    #: 未传入消息时使用的默认错误描述
    default_message: str = "Minecraft Pinger 发生未知错误"

    def __init__(
        self,
        message: str = "",
        *,
        details: Optional[Dict[str, Any]] = None
    ):
        """
        初始化异常

        Args:
            message: 错误描述信息，为空时使用类的 default_message
            details: 附加的上下文信息（如 host、port、阶段等），可被序列化上报
        """
        self.message = message or self.default_message
        self.details: Dict[str, Any] = dict(details) if details else {}
        super().__init__(self.message)

    def __str__(self) -> str:
        """返回可读的错误字符串，附带上下文信息"""
        if self.details:
            detail_str = ", ".join(f"{k}={v!r}" for k, v in self.details.items())
            return f"{self.message} ({detail_str})"
        return self.message

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.message!r}, details={self.details!r})"

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典，便于 JSON 上报或日志输出"""
        return {
            "type": type(self).__name__,
            "message": self.message,
            "details": dict(self.details),
        }


class ConnectionError(MinecraftPingerError):
    """
    连接相关异常

    用于描述建立连接、发送数据、接收数据过程中的失败
    （连接超时、连接被拒绝、对端关闭连接、读写超时等）。
    """

    default_message: str = "无法建立或维持与服务器的连接"

    def __init__(
        self,
        message: str = "",
        *,
        host: Optional[str] = None,
        port: Optional[int] = None,
        stage: Optional[str] = None,
        cause: Optional[BaseException] = None,
        details: Optional[Dict[str, Any]] = None
    ):
        """
        初始化连接异常

        Args:
            message: 错误描述信息
            host: 目标主机地址
            port: 目标端口
            stage: 出错阶段，如 "connect"（建立连接）、"send"（发送）、"recv"（接收）
            cause: 导致该异常的底层异常（socket 错误等）
            details: 其他附加上下文信息
        """
        self.host = host
        self.port = port
        self.stage = stage
        self.cause = cause

        extra = dict(details) if details else {}
        if host is not None:
            extra.setdefault("host", host)
        if port is not None:
            extra.setdefault("port", port)
        if stage is not None:
            extra.setdefault("stage", stage)
        if cause is not None:
            extra.setdefault("cause", f"{type(cause).__name__}: {cause}")

        self.target = f"{host}:{port}" if host else None
        if self.target is not None:
            extra.setdefault("target", self.target)

        super().__init__(message, details=extra)

    @property
    def is_timeout(self) -> bool:
        """是否由超时引起"""
        if isinstance(self.cause, (TimeoutError, socket.timeout)):
            return True
        return "超时" in self.message or "timeout" in self.message.lower()

    def to_dict(self) -> Dict[str, Any]:
        data = super().to_dict()
        data["details"].update({
            "host": self.host,
            "port": self.port,
            "stage": self.stage,
            "is_timeout": self.is_timeout,
        })
        return data


class ProtocolError(MinecraftPingerError):
    """
    协议解析相关异常

    用于描述 Minecraft 协议层的数据异常
    （VarInt 格式错误、数据包长度非法、数据不完整、JSON 解析失败等）。
    """

    default_message: str = "Minecraft 协议数据解析失败"

    #: raw_data 在 details 中保留的最大字节数
    MAX_RAW_PREVIEW = 32

    def __init__(
        self,
        message: str = "",
        *,
        stage: Optional[str] = None,
        packet_id: Optional[int] = None,
        raw_data: Optional[Union[bytes, bytearray, str]] = None,
        details: Optional[Dict[str, Any]] = None
    ):
        """
        初始化协议异常

        Args:
            message: 错误描述信息
            stage: 出错阶段，如 "varint"（VarInt 解码）、"packet"（数据包读取）、
                   "json"（状态响应解析）、"ping"（Ping/Pong）、"resource"（资源/模组信息解析）
            packet_id: 相关的数据包 ID
            raw_data: 相关的原始数据片段，用于排查问题
            details: 其他附加上下文信息
        """
        self.stage = stage
        self.packet_id = packet_id
        self.raw_data = raw_data

        extra = dict(details) if details else {}
        if stage is not None:
            extra.setdefault("stage", stage)
        if packet_id is not None:
            extra.setdefault("packet_id", f"0x{packet_id:02X}" if isinstance(packet_id, int) else packet_id)
        if raw_data is not None:
            if isinstance(raw_data, (bytes, bytearray)):
                preview = bytes(raw_data[:self.MAX_RAW_PREVIEW])
                extra.setdefault("raw_data", preview.hex())
                extra.setdefault("raw_size", len(raw_data))
            else:
                extra.setdefault("raw_data", raw_data)

        super().__init__(message, details=extra)

    @property
    def truncated_data(self) -> Optional[bytes]:
        """返回截断后的原始字节数据，便于调试"""
        if isinstance(self.raw_data, (bytes, bytearray)):
            return bytes(self.raw_data[:self.MAX_RAW_PREVIEW])
        return None

    def to_dict(self) -> Dict[str, Any]:
        data = super().to_dict()
        data["details"].update({
            "stage": self.stage,
            "packet_id": self.packet_id,
        })
        return data


class MinecraftPinger:
    """
    Minecraft Java 版服务器列表 Ping 工具
    """

    # Minecraft 协议常量
    STATE_HANDSHAKE = 0
    STATE_STATUS = 1
    STATE_LOGIN = 2

    # 最大 JSON 响应大小（防止恶意服务器）
    MAX_JSON_SIZE = 1024 * 1024  # 1MB

    def __init__(
        self,
        host: str,
        port: int = 25565,
        protocol_version: int = 775,
        timeout: float = 5.0,
        retries: int = 2,
        retry_delay: float = 1.0,
        enable_ping: bool = True,
        dns_query: Optional[DNSQuery] = None,
        enable_srv: bool = True,
        force_srv: bool = False
    ):
        """
        初始化 Minecraft Pinger

        Args:
            host: 服务器地址（IP 或域名）
            port: 服务器端口，默认 25565
            protocol_version: 协议版本号，默认 775 (1.21)
            timeout: 连接和读取超时时间（秒）
            retries: 失败重试次数（不包括首次尝试）
            retry_delay: 重试间隔（秒）
            enable_ping: 是否执行 Ping 测量延迟
            dns_query: 可复用的 DNSQuery 实例，为 None 时自动创建
            enable_srv: 是否启用 SRV 记录解析（默认 True）
        """
        self.original_host = host
        self.host = host
        self.port = port
        self.protocol_version = protocol_version
        self.timeout = timeout
        self.retries = retries
        self.retry_delay = retry_delay
        self.enable_ping = enable_ping

        # DNS 解析相关
        self.dns = dns_query if dns_query is not None else DNSQuery()
        self.enable_srv = enable_srv
        self._srv_resolved = False
        self._srv_targets = []  # 存储解析出的 SRV 目标列表
        self.force_srv = force_srv

        try:
            ipaddress.ip_address(self.original_host)
            self._is_ip = True
        except ValueError:
            self._is_ip = False

    @staticmethod
    def _weighted_random_choice(srv_records):

        if not srv_records:
            return None
        
        # 按优先级分组
        priority_groups = {}
        for record in srv_records:
            priority = record.data.priority
            priority_groups.setdefault(priority, []).append(record)
        
        # 选择最高优先级（数字最小）
        best_priority = min(priority_groups.keys())
        candidates = priority_groups[best_priority]
        
        # 同优先级内加权随机选择
        total_weight = sum(r.data.weight for r in candidates)
        if total_weight == 0:
            return random.choice(candidates)
        
        rand = random.randint(0, total_weight - 1)
        cumulative = 0
        for r in candidates:
            cumulative += r.data.weight
            if rand < cumulative:
                return r
        return candidates[-1]

    def _resolve_srv(self):
        if self._srv_resolved:
            return

        if self._is_ip:
            logger.info(f"输入为 IP 地址，跳过 SRV 解析: {self.host}:{self.port}")
            self._srv_resolved = True
            return

        if self.enable_srv or self.force_srv:
            srv_domain = f'_minecraft._tcp.{self.original_host}'
            try:
                records = self.dns.query(srv_domain, DNSQuery.TYPE_SRV, use_cache=True)
                if records:
                    srv_records = [r for r in records if r.type == DNSQuery.TYPE_SRV]
                    if srv_records:
                        chosen = self._weighted_random_choice(srv_records)
                        if chosen:
                            new_host = chosen.data.target.rstrip('.')
                            new_port = chosen.data.port
                            logger.info(f"SRV 解析成功: {self.original_host} -> {new_host}:{new_port}")
                            self.host = new_host
                            self.port = new_port
                            self._srv_targets = []
                    elif self.force_srv:
                        logger.warning(f"强制 SRV 解析，但未找到有效的 SRV 记录")
                elif self.force_srv:
                    logger.warning(f"强制 SRV 解析，但 {srv_domain} 查询无结果")
            except Exception as e:
                if self.force_srv:
                    logger.error(f"强制 SRV 解析失败: {e}")
                else:
                    logger.warning(f"SRV 解析异常（非强制模式）: {e}")

        self._srv_resolved = True

    @contextmanager
    def _create_socket(self, connect_timeout: Optional[float] = None):
        """创建并管理 socket 连接，自动支持 IPv4/IPv6"""
        sock = None
        timeout = connect_timeout if connect_timeout is not None else self.timeout
        try:
            # create_connection 会调用 getaddrinfo 并依次尝试所有地址（包括 IPv6）
            sock = socket.create_connection((self.host, self.port), timeout=timeout)
            sock.settimeout(self.timeout)  # 后续 recv 超时
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # 设置 SO_KEEPALIVE 防止长时间空闲断开
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            yield sock
        except OSError as e:
            # 将所有底层 socket 错误统一为自定义 ConnectionError
            raise ConnectionError(f"连接失败 {self.host}:{self.port} - {e}") from e
        finally:
            if sock:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                finally:
                    sock.close()

    @staticmethod
    def encode_varint(value: int) -> bytes:
        """将整数编码为 VarInt"""
        if value < 0:
            raise ValueError("VarInt cannot be negative")
        buf = []
        while True:
            temp = value & 0x7F
            value >>= 7
            if value != 0:
                temp |= 0x80
            buf.append(temp)
            if value == 0:
                break
        return bytes(buf)

    @staticmethod
    def decode_varint(stream: BytesIO) -> int:
        """从字节流解码 VarInt"""
        value = 0
        shift = 0
        while True:
            byte_data = stream.read(1)
            if not byte_data:
                raise ProtocolError("Unexpected end of VarInt stream")
            b = byte_data[0]
            value |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
            if shift >= 32:
                raise ProtocolError("VarInt too large")
        return value

    def _write_packet(self, sock: socket.socket, packet_id: int, data: bytes):
        """发送完整的 Minecraft 数据包"""
        packet_data = self.encode_varint(packet_id) + data
        full_packet = self.encode_varint(len(packet_data)) + packet_data
        try:
            sock.sendall(full_packet)
        except OSError as e:
            raise ConnectionError(f"发送数据包失败: {e}")

    def _read_packet(self, sock: socket.socket) -> bytes:
        """读取完整的 Minecraft 数据包"""
        length = self._read_varint_from_socket(sock)
        if length <= 0:
            raise ProtocolError(f"Invalid packet length: {length}")
        if length > self.MAX_JSON_SIZE + 10:
            raise ProtocolError(f"Packet too large: {length} bytes")

        data = bytearray()
        bytes_read = 0
        while bytes_read < length:
            try:
                chunk = sock.recv(min(length - bytes_read, 4096))
                if not chunk:
                    raise ConnectionError("Connection closed while reading packet")
                data.extend(chunk)
                bytes_read += len(chunk)
            except socket.timeout:
                raise ConnectionError(f"读取数据包超时 (已读取 {bytes_read}/{length} bytes)")
            except OSError as e:
                raise ConnectionError(f"读取数据包失败: {e}")
        return bytes(data)

    def _read_varint_from_socket(self, sock: socket.socket) -> int:
        """从 socket 直接读取 VarInt"""
        value = 0
        shift = 0
        while True:
            try:
                byte_data = sock.recv(1)
            except socket.timeout:
                raise ConnectionError("读取 VarInt 超时")
            if not byte_data:
                raise ConnectionError("Connection closed while reading VarInt")
            b = byte_data[0]
            value |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
            if shift >= 32:
                raise ProtocolError("VarInt too large")
        return value

    def _send_handshake(self, sock: socket.socket):
        """发送握手包"""
        host_bytes = self.host.encode('utf-8')
        handshake_data = (
            self.encode_varint(self.protocol_version) +
            self.encode_varint(len(host_bytes)) +
            host_bytes +
            struct.pack('>H', self.port) +
            self.encode_varint(self.STATE_STATUS)
        )
        self._write_packet(sock, 0x00, handshake_data)

    def _do_ping(self, sock: socket.socket) -> int:
        """
        执行 Ping/Pong 并返回延迟（毫秒）
        使用高性能计时器避免系统时间调整影响
        """
        ping_start = time.perf_counter()
        ping_payload = struct.pack('>Q', int(ping_start * 1000))
        self._write_packet(sock, 0x01, ping_payload)

        response = self._read_packet(sock)
        stream = BytesIO(response)
        packet_id = self.decode_varint(stream)
        if packet_id != 0x01:
            raise ProtocolError(f"Expected Pong packet (ID 0x01), got {packet_id}")

        pong_payload = stream.read(8)
        if len(pong_payload) != 8:
            raise ProtocolError("Incomplete Pong payload")
        
        # 使用 perf_counter 计算真实往返时间，不受系统时间调整影响
        ping_end = time.perf_counter()
        ping_ms = int((ping_end - ping_start) * 1000)
        return max(ping_ms, 0)

    def _parse_status_response(self, data: bytes) -> Dict[str, Any]:
        """解析 Status Response 包，返回 JSON 数据"""
        stream = BytesIO(data)
        packet_id = self.decode_varint(stream)
        if packet_id != 0x00:
            raise ProtocolError(f"Expected Status Response (ID 0x00), got {packet_id}")

        json_length = self.decode_varint(stream)
        if json_length > self.MAX_JSON_SIZE:
            raise ProtocolError(f"JSON response too large: {json_length} bytes")

        json_bytes = stream.read(json_length)
        if len(json_bytes) != json_length:
            raise ProtocolError("Incomplete JSON data")
        
        try:
            return json.loads(json_bytes.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ProtocolError(f"Invalid JSON response: {e}")
        
    def _decode_optimized(self, d: str) -> bytes:
        """将 Forge 的 UTF-16 优化字符串还原为原始字节流"""
        if len(d) < 2:
            return b""
        
        # 前两个字符拼出原始数据的总长度（15位一组）
        size = ord(d[0]) | (ord(d[1]) << 15)
        
        buf = bytearray()
        value = 0
        bits = 0
        
        # 从第三个字符开始，每个字符贡献 15 位
        for char in d[2:]:
            value |= (ord(char) & 0x7FFF) << bits
            bits += 15
            while bits >= 8:
                buf.append(value & 0xFF)
                value >>= 8
                bits -= 8
            if len(buf) >= size:
                break
        
        # 处理剩余不足 8 位的尾巴
        while len(buf) < size:
            buf.append(value & 0xFF)
            value >>= 8
            bits -= 8
        
        return bytes(buf[:size])
    
    def _parse_forge_mods(self, d: str) -> list[dict]:
        """解码 d 字段，返回 mod 列表 [{"modid": ..., "version": ...}, ...]"""
        data = self._decode_optimized(d)
        offset = 0
        
        # 1. 读取 truncated (bool，占1字节)
        if offset >= len(data):
            return []
        _truncated = data[offset] != 0
        offset += 1
        
        # 2. 读取 mod 数量 (unsigned short，大端序，2字节)
        if offset + 2 > len(data):
            return []
        mod_count = int.from_bytes(data[offset:offset+2], "big")
        offset += 2
        
        mods = []
        for _ in range(mod_count):
            # 每个 mod 开头有一个 VarInt 标志位：最低位为 1 表示“忽略版本号”
            flags, offset = self._read_varint_from_bytes(data, offset)
            ignore_version = (flags & 0x01) != 0
            channel_count = flags >> 1  # 高位是 channel 数量
            
            # 读取 modid
            modid, offset = self._read_utf_from_bytes(data, offset)
            
            # 读取版本号（除非标志位说忽略）
            if ignore_version:
                version = "IGNORE_SERVER_ONLY"
            else:
                version, offset = self._read_utf_from_bytes(data, offset)
            
            # 跳过该 mod 关联的 channel 列表（每个 channel：名字+版本+required 布尔值）
            for _ in range(channel_count):
                _, offset = self._read_utf_from_bytes(data, offset)  # channel 名
                _, offset = self._read_utf_from_bytes(data, offset)  # channel 版本
                offset += 1  # required (bool，1字节)
            
            mods.append({"modid": modid, "version": version})
        
        return mods


    def _read_varint_from_bytes(self, data: bytes, offset: int) -> tuple[int, int]:
        """从字节流中读取 VarInt，返回 (值, 新偏移量)"""
        value = 0
        shift = 0
        while True:
            if offset >= len(data):
                raise ProtocolError("VarInt 数据不完整")
            b = data[offset]
            offset += 1
            value |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
            if shift >= 32:
                raise ProtocolError("VarInt 过大")
        return value, offset


    def _read_utf_from_bytes(self, data: bytes, offset: int) -> tuple[str, int]:
        """从字节流中读取带 VarInt 长度前缀的 UTF-8 字符串"""
        length, offset = self._read_varint_from_bytes(data, offset)
        end = offset + length
        if end > len(data):
            raise ProtocolError("字符串长度超出数据范围")
        return data[offset:end].decode("utf-8"), end

    def _build_result(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """从原始 JSON 构建标准化结果"""
        result = {
            "success": True,
            "version_name": "Unknown",
            "protocol": 0,
            "online_players": 0,
            "max_players": 0,
            "player_sample": [],
            "description": "",
            "description_raw": None,
            "favicon": None,
            "mod_info": None  # Forge/Fabric 模组信息
        }

        if "version" in data:
            result["version_name"] = data["version"].get("name", "Unknown")
            result["protocol"] = data["version"].get("protocol", 0)

        if "players" in data:
            players = data["players"]
            result["online_players"] = players.get("online", 0)
            result["max_players"] = players.get("max", 0)
            sample = players.get("sample", [])
            if sample:
                result["player_sample"] = [
                    {"name": p.get("name", "Unknown"), "id": p.get("id", "")}
                    for p in sample if isinstance(p, dict)
                ]

        if "description" in data:
            desc = data["description"]
            result["description_raw"] = desc
            result["description"] = self._parse_chat_component(desc)

        if "favicon" in data:
            result["favicon"] = data["favicon"]

        # 模组信息（Forge/Fabric 等）
        if "modinfo" in data:
            result["mod_info"] = data["modinfo"]
        if "forgeData" in data:
            forge = data["forgeData"]
            d = forge.pop("d", None)          # 先取出并删掉原始 d
            if d:
                try:
                    raw_bytes = self._decode_optimized(d)          # 还原成二进制
                    forge["d_base64"] = base64.b64encode(raw_bytes).decode("ascii")
                except Exception as e:
                    logger.debug(f"Forge d 字段 base64 转换失败: {e}")
                    forge["d_base64"] = None

                try:
                    forge["mods"] = self._parse_forge_mods(d)      # 顺便解出 mod 列表
                except Exception as e:
                    logger.debug(f"Forge mod 列表解码失败: {e}")

            result["mod_info"] = forge

        return result

    def _parse_chat_component(self, component: Union[str, Dict[str, Any]], 
                              default_color: str = "") -> str:
        """
        递归解析 Minecraft 聊天组件为纯文本
        
        支持更多格式：
        - text, translate, with
        - extra, color, bold, italic 等样式（忽略，仅提取文本）
        - keybind, score, selector 等特殊组件
        """
        if isinstance(component, str):
            return component
        if not isinstance(component, dict):
            return str(component)

        parts = []

        # 提取直接文本内容
        if "text" in component:
            parts.append(component["text"])

        # 翻译文本
        if "translate" in component:
            key = component["translate"]
            with_args = component.get("with", [])
            if with_args:
                try:
                    args = [self._parse_chat_component(arg) for arg in with_args]
                    # 简单的占位符替换
                    text = key
                    for arg in args:
                        if "%s" in text:
                            text = text.replace("%s", arg, 1)
                        elif "%%s" in text:
                            text = text.replace("%%s", "%s", 1)
                        else:
                            text += arg
                    parts.append(text)
                except Exception:
                    parts.append(key)
            else:
                parts.append(key)

        # 快捷键绑定
        if "keybind" in component:
            parts.append(f"[{component['keybind']}]")

        # 计分板值
        if "score" in component:
            score = component["score"]
            name = score.get("name", "?")
            objective = score.get("objective", "?")
            parts.append(f"[{name}:{objective}]")

        # 实体选择器
        if "selector" in component:
            parts.append(f"[{component['selector']}]")

        # 递归处理子元素
        if "extra" in component:
            for child in component["extra"]:
                parts.append(self._parse_chat_component(child))

        # 处理换行符（某些服务器用 \n 分隔多行 MOTD）
        text = "".join(parts)
        
        # 清理格式代码（§ 符号 + 颜色/格式代码）
        import re
        text = re.sub(r'§[0-9a-fk-or]', '', text, flags=re.IGNORECASE)
        
        return text

    def _query_once(self) -> Dict[str, Any]:
        """执行单次查询（不包含重试逻辑）"""
        with self._create_socket() as sock:
            # 握手
            self._send_handshake(sock)
            
            # 请求状态
            self._write_packet(sock, 0x00, b'')  # Status Request
            
            # 读取响应
            response_data = self._read_packet(sock)
            response = self._parse_status_response(response_data)

            # 测量延迟
            ping_ms = None
            if self.enable_ping:
                try:
                    ping_ms = self._do_ping(sock)
                except Exception as e:
                    logger.debug(f"Ping 测量失败: {e}")

            result = self._build_result(response)
            if ping_ms is not None:
                result["ping"] = ping_ms
            return result

    def query(self) -> Dict[str, Any]:
        """
        执行服务器查询（自动 SRV + IPv4/IPv6 双栈）
        
        Returns:
            包含服务器信息的字典，成功时 "success" 为 True
        """
        # 在重试前完成一次 SRV 解析
        if not self._srv_resolved:
            self._resolve_srv()

        last_error = None
        for attempt in range(self.retries + 1):
            try:
                result = self._query_once()
                # 添加解析信息
                result["resolved_host"] = self.host
                result["resolved_port"] = self.port
                result["original_host"] = self.original_host
                return result
            except ConnectionError as e:
                last_error = str(e)
                logger.debug(f"连接尝试 {attempt + 1}/{self.retries + 1} 失败: {e}")
                if attempt < self.retries:
                    time.sleep(self.retry_delay)
                    continue
                else:
                    return {
                        "success": False,
                        "error": f"连接失败: {last_error}",
                        "host": self.host,
                        "port": self.port
                    }
            except ProtocolError as e:
                return {
                    "success": False,
                    "error": f"协议错误: {e}",
                    "host": self.host,
                    "port": self.port
                }
            except Exception as e:
                logger.error(f"未预期的错误: {e}", exc_info=True)
                return {
                    "success": False,
                    "error": f"未预期的错误: {e}",
                    "host": self.host,
                    "port": self.port
                }

        return {
            "success": False,
            "error": f"所有重试均失败: {last_error}",
            "host": self.host,
            "port": self.port
        }

    def query_simple(self) -> Optional[Dict[str, Any]]:
        """简化查询，失败返回 None"""
        result = self.query()
        return result if result.get("success") else None

    def get_status_string(self) -> str:
        """获取格式化的状态字符串"""
        result = self.query()
        if not result.get("success"):
            return f" {result.get('error', 'Unknown error')}"

        version = result.get("version_name", "Unknown")
        online = result.get("online_players", 0)
        max_players = result.get("max_players", 0)
        ping = result.get("ping", -1)
        motd = result.get("description", "")

        parts = [f" {version}", f" {online}/{max_players}"]
        if ping is not None and ping >= 0:
            parts.append(f" {ping}ms")
        if motd:
            # 截取第一行 MOTD
            motd_first_line = motd.split('\n')[0][:50]
            parts.append(f" {motd_first_line}")
        return " | ".join(parts)

    # --------------------- 新增：并发批量查询 ---------------------
    @staticmethod
    def query_multiple(
        servers: List[Dict[str, Any]],
        max_workers: int = 10,
        timeout: float = 5.0,
        retries: int = 2,
        enable_ping: bool = True,
        dns_servers: Optional[List[str]] = None
    ) -> Generator[Dict[str, Any], None, None]:
        """
        批量并发查询多个 Minecraft 服务器，每完成一个立即 yield 出去

        :param servers: 服务器信息列表，每项为 dict，可包含：
            - host (str): 服务器地址（必填）
            - port (int): 端口，默认 25565
            - protocol_version (int): 协议版本，默认 775
            - id / name (any): 调用者用来标识该服务器的数据，会原样返回
        :param max_workers: 最大并发线程数
        :param timeout: 每个服务器的连接超时（秒）
        :param retries: 重试次数
        :param enable_ping: 是否测量 Ping
        :param dns_servers: 自定义 DNS 服务器列表，为空则使用系统默认
        :yield: 每完成一个查询，yield 一个结果字典，格式：
            {
                "status": 1,           # 1 表示该服务器查询已完成
                "host": "原始host",
                "port": 原始端口,
                "identifier": 调用者传入的 id 或整个原始 dict,
                "result": {            # MinecraftPinger.query() 的返回结果
                    "success": True/False,
                    ...
                }
            }
        """
        # 自定义 DNS（如果需要）
        dns = DNSQuery(dns_servers=dns_servers) if dns_servers else None

        def _query_one(server_info):
            """单次查询工作线程"""
            host = server_info["host"]
            port = server_info.get("port", 25565)
            protocol = server_info.get("protocol_version", 775)

            pinger = MinecraftPinger(
                host=host,
                port=port,
                protocol_version=protocol,
                timeout=timeout,
                retries=retries,
                enable_ping=enable_ping,
                dns_query=dns,
            )
            result = pinger.query()

            return {
                "status": 1,
                "host": host,
                "port": port,
                "identifier": server_info.get("id", server_info),  # 保留原始标识
                "result": result,
            }

        # 使用 Queue 收集已完成的任务，避免顺序阻塞
        finished_queue = Queue()
        total = len(servers)

        def worker(server):
            try:
                finished_queue.put(_query_one(server))
            except Exception as e:
                # 极端异常也包装成完成状态
                finished_queue.put({
                    "status": 1,
                    "host": server.get("host", "unknown"),
                    "port": server.get("port", 25565),
                    "identifier": server.get("id", server),
                    "result": {
                        "success": False,
                        "error": f"内部异常: {e}",
                        "host": server.get("host", "unknown"),
                        "port": server.get("port", 25565),
                    }
                })

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            # 一次性提交所有任务
            for s in servers:
                executor.submit(worker, s)

            # 按完成顺序从队列取出，直到取出 total 个结果
            for _ in range(total):
                yield finished_queue.get()


# ------------------- 使用示例 -------------------
if __name__ == "__main__":
    # 单个服务器查询示例
    print("=== 单个服务器查询 ===")
    custom_dns = DNSQuery(dns_servers=['1.1.1.1', '8.8.8.8'])
    pinger = MinecraftPinger("mc.hypixel.net", dns_query=custom_dns)
    result = pinger.query()
    if result["success"]:
        print(f" {result['version_name']} | {result['online_players']}/{result['max_players']} | {result.get('ping', '?')}ms")
    else:
        print(f" 查询失败: {result['error']}")

    # 并发批量查询示例
    print("\n=== 并发批量查询（实时返回） ===")
    servers_to_query = [
        {"host": "mc.hypixel.net", "id": "Hypixel"},
        {"host": "play.minemen.club", "id": "Minemen"},
        {"host": "us.mineplex.com", "id": "Mineplex"},
    ]

    for done in MinecraftPinger.query_multiple(servers_to_query, max_workers=5):
        identifier = done["identifier"]
        res = done["result"]
        if res["success"]:
            print(f" {identifier}: {res['version_name']} | {res['online_players']}/{res['max_players']} | {res.get('ping', '?')}ms")
        else:
            print(f" {identifier}: {res.get('error', 'unknown error')}")
