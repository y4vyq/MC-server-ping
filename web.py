import json
import os
import time
import asyncio
from urllib.parse import urlparse, parse_qs
from typing import List, Dict, Any, Optional
import logging
from pathlib import Path
import concurrent.futures

from mcpinger import MinecraftPinger
from dns import DNSQuery

# ==================== 配置类 ====================
class Config:
    HOST = '0.0.0.0'
    PORT = 5000
    TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates')
    STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
    MAX_WORKERS = 50
    QUERY_TIMEOUT = 10.0
    APP_VERSION = "2.0.0"
    CACHE_TTL = 60
    DNS_CACHE_SIZE = 256
    DNS_CACHE_TTL = 300
    MAX_STATIC_FILE_SIZE = 1024 * 1024  # 1MB 以下的小文件预加载到内存


logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


# ==================== Minecraft Pinger 连接池 ====================
class AsyncMinecraftPingerPool:
    """异步 Minecraft Pinger 连接池（优化版）"""
    
    def __init__(self, max_workers: int = None, timeout: float = None):
        self.max_workers = max_workers or Config.MAX_WORKERS
        self.timeout = timeout or Config.QUERY_TIMEOUT
        self._semaphore = asyncio.Semaphore(self.max_workers)
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="MinecraftPinger"
        )
        self._cache = {}
        self._cache_ttl = Config.CACHE_TTL
        self._stats = {
            'total_queries': 0,
            'cache_hits': 0,
            'cache_misses': 0,
            'dns_cache_hits': 0,
            'dns_cache_misses': 0,
        }
        self._dns_query = DNSQuery(
            cache_size=Config.DNS_CACHE_SIZE,
            cache_ttl=Config.DNS_CACHE_TTL
        )
    
    async def query_single(self, host: str, port: int = 25565) -> Dict[str, Any]:
        """异步查询单个服务器"""
        cache_key = f"{host}:{port}"
        
        if cache_key in self._cache:
            cached = self._cache[cache_key]
            if time.time() - cached['timestamp'] < self._cache_ttl:
                self._stats['cache_hits'] += 1
                logger.debug(f"缓存命中: {cache_key}")
                return cached['data'].copy()
        
        self._stats['cache_misses'] += 1
        self._stats['total_queries'] += 1
        
        async with self._semaphore:
            try:
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(
                    self._executor,
                    self._sync_query,
                    host, port
                )
                
                dns_stats = self._dns_query.get_stats()
                self._stats['dns_cache_hits'] = dns_stats.get('cache_hits', 0)
                self._stats['dns_cache_misses'] = dns_stats.get('cache_misses', 0)
                
                if result.get('success', False):
                    self._cache[cache_key] = {
                        'data': result.copy(),
                        'timestamp': time.time()
                    }
                return result
            except Exception as e:
                logger.error(f"查询 {cache_key} 失败: {e}")
                return {
                    "success": False,
                    "error": str(e),
                    "host": host,
                    "port": port
                }
    
    def _sync_query(self, host: str, port: int) -> Dict[str, Any]:
        """同步查询（在线程池中执行）"""
        pinger = MinecraftPinger(
            host, port, 
            timeout=self.timeout,
            dns_query=self._dns_query
        )
        return pinger.query()
    
    async def query_batch(self, servers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """批量异步查询"""
        if not servers:
            return []
        
        unique_servers = {}
        for server in servers:
            host = server.get('host', '127.0.0.1')
            port = server.get('port', 25565)
            key = f"{host}:{port}"
            if key not in unique_servers:
                unique_servers[key] = {'host': host, 'port': port}
        
        tasks = []
        for server in unique_servers.values():
            task = asyncio.create_task(
                self.query_single(server['host'], server['port'])
            )
            tasks.append(task)
        
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        processed_results = []
        server_list = list(unique_servers.values())
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                processed_results.append({
                    "success": False,
                    "error": f"查询异常: {result}",
                    "host": server_list[i]['host'],
                    "port": server_list[i]['port']
                })
            else:
                processed_results.append(result)
        
        return processed_results
    
    def clear_cache(self, host: str = None, port: int = None):
        """清理缓存"""
        if host is None:
            self._cache.clear()
            self._dns_query.clear_cache()
            logger.info("已清理所有缓存")
        elif port is not None:
            key = f"{host}:{port}"
            self._cache.pop(key, None)
            logger.info(f"已清理缓存: {key}")
        else:
            keys_to_remove = [k for k in self._cache.keys() if k.startswith(f"{host}:")]
            for k in keys_to_remove:
                self._cache.pop(k, None)
            logger.info(f"已清理 {len(keys_to_remove)} 条缓存 (host={host})")
    
    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息（包含 DNS 缓存统计）"""
        stats = self._stats.copy()
        stats['cache_size'] = len(self._cache)
    
        # ✅ 使用标准公式：hits / (hits + misses)
        total = stats['cache_hits'] + stats['cache_misses']
        stats['cache_hit_rate'] = f"{(stats['cache_hits'] / max(1, total) * 100):.1f}%"
    
        # DNS 缓存统计
        dns_stats = self._dns_query.get_stats()
        stats['dns_cache_size'] = dns_stats.get('cache_size', 0)
        stats['dns_cache_maxsize'] = dns_stats.get('cache_maxsize', 0)
    
        dns_total = stats.get('dns_cache_hits', 0) + stats.get('dns_cache_misses', 0)
        if dns_total > 0:
            stats['dns_cache_hit_rate'] = f"{(stats['dns_cache_hits'] / dns_total * 100):.1f}%"
        else:
            stats['dns_cache_hit_rate'] = "0.0%"
    
        return stats

    
    def shutdown(self):
        """关闭线程池"""
        if hasattr(self, '_executor'):
            self._executor.shutdown(wait=True)
            logger.info("线程池已关闭")


# ==================== HTML 工具函数 ====================
def escape_html(text: str) -> str:
    """转义 HTML 特殊字符"""
    if not isinstance(text, str):
        return str(text)
    return (text
            .replace('&', '&amp;')
            .replace('<', '&lt;')
            .replace('>', '&gt;')
            .replace('"', '&quot;')
            .replace("'", '&#39;'))


# ==================== 模板引擎 ====================
class TemplateEngine:
    """模板引擎（预加载模板到内存）"""
    
    def __init__(self, template_dir: str = None):
        self.template_dir = template_dir or Config.TEMPLATE_DIR
        self._templates = {}
        self._load_templates()
    
    def _load_templates(self):
        """启动时加载所有模板到内存"""
        if not os.path.exists(self.template_dir):
            logger.warning(f"模板目录不存在: {self.template_dir}")
            return
        
        for filename in os.listdir(self.template_dir):
            if filename.endswith('.html'):
                path = os.path.join(self.template_dir, filename)
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        content = f.read()
                    self._templates[filename] = content
                    logger.info(f"已加载模板: {filename} ({len(content)} 字符)")
                except Exception as e:
                    logger.error(f"加载模板失败 {filename}: {e}")
        
        logger.info(f"共加载 {len(self._templates)} 个模板到内存")
    
    def render(self, template_name: str, context: Dict[str, Any] = None) -> str:
        """渲染模板"""
        content = self._templates.get(template_name)
        if content is None:
            return f"<h1>404 Template Not Found: {template_name}</h1>"
        
        if context:
            result = content
            for key, value in context.items():
                placeholder = f'{{{{ {key} }}}}'
                escaped_value = escape_html(value)
                result = result.replace(placeholder, escaped_value)
            return result
        
        return content
    
    def reload(self):
        """重新加载模板"""
        self._templates.clear()
        self._load_templates()
        logger.info("模板已重新加载")


# ==================== 静态文件管理器 ====================
class StaticFileManager:
    """静态文件管理器（小文件预加载到内存）"""
    
    def __init__(self, static_dir: str = None, max_size: int = None):
        self.static_dir = static_dir or Config.STATIC_DIR
        self.max_size = max_size or Config.MAX_STATIC_FILE_SIZE
        self._files = {}
        self._load_static_files()
    
    def _load_static_files(self):
        """加载静态文件到内存"""
        if not os.path.exists(self.static_dir):
            return
        
        content_types = {
            '.css': 'text/css',
            '.js': 'application/javascript',
            '.png': 'image/png',
            '.jpg': 'image/jpeg',
            '.jpeg': 'image/jpeg',
            '.svg': 'image/svg+xml',
            '.ico': 'image/x-icon',
            '.txt': 'text/plain',
            '.html': 'text/html',
            '.json': 'application/json',
            '.xml': 'application/xml',
            '.webp': 'image/webp',
            '.woff': 'font/woff',
            '.woff2': 'font/woff2',
            '.ttf': 'font/ttf',
        }
        
        for root, _, files in os.walk(self.static_dir):
            for filename in files:
                full_path = os.path.join(root, filename)
                rel_path = os.path.relpath(full_path, self.static_dir)
                rel_path = '/static/' + rel_path.replace('\\', '/')
                
                file_size = os.path.getsize(full_path)
                if file_size > self.max_size:
                    logger.debug(f"跳过大文件: {rel_path} ({file_size} bytes)")
                    continue
                
                try:
                    ext = os.path.splitext(filename)[1].lower()
                    content_type = content_types.get(ext, 'application/octet-stream')
                    
                    with open(full_path, 'rb') as f:
                        content = f.read()
                    
                    last_modified = os.path.getmtime(full_path)
                    self._files[rel_path] = {
                        'content': content,
                        'content_type': content_type,
                        'last_modified': last_modified,
                        'size': len(content)
                    }
                    logger.debug(f"已加载静态文件: {rel_path} ({len(content)} bytes)")
                except Exception as e:
                    logger.error(f"加载静态文件失败 {full_path}: {e}")
        
        logger.info(f"共加载 {len(self._files)} 个静态文件到内存")
    
    def get(self, path: str) -> Optional[Dict[str, Any]]:
        """获取静态文件内容"""
        return self._files.get(path)
    
    def reload(self):
        """重新加载静态文件"""
        self._files.clear()
        self._load_static_files()
        logger.info("静态文件已重新加载")


# ==================== HTTP 服务器 ====================
class AsyncMinecraftQueryServer:
    """异步 Minecraft 查询服务器（优化版）"""
    
    def __init__(self, host: str = None, port: int = None, max_workers: int = None):
        self.host = host or Config.HOST
        self.port = port or Config.PORT
        self.pinger_pool = AsyncMinecraftPingerPool(max_workers=max_workers)
        self.template_engine = TemplateEngine()
        self.static_manager = StaticFileManager()
        self._start_time = time.time()
    
    async def handle_request(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """处理单个 HTTP 请求"""
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=30)
            if not request_line:
                return
            
            request_line = request_line.decode('utf-8').strip()
            method, path, version = request_line.split(' ', 2)
            
            parsed = urlparse(path)
            path = parsed.path
            query_params = parse_qs(parsed.query)
            
            headers = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=30)
                if not line or line == b'\r\n':
                    break
                line = line.decode('utf-8').strip()
                if ':' in line:
                    key, value = line.split(':', 1)
                    headers[key.strip().lower()] = value.strip()
            
            body = b''
            if 'content-length' in headers:
                content_length = int(headers['content-length'])
                if content_length > 0 and content_length < 1024 * 1024:
                    body = await asyncio.wait_for(
                        reader.readexactly(content_length),
                        timeout=30
                    )
            
            if method == 'GET':
                await self._handle_get(path, query_params, writer)
            elif method == 'POST':
                await self._handle_post(path, body, writer)
            else:
                await self._send_error(writer, 405, "Method Not Allowed")
        
        except asyncio.TimeoutError:
            logger.warning("请求超时")
            try:
                await self._send_error(writer, 408, "Request Timeout")
            except:
                pass
        except Exception as e:
            logger.error(f"处理请求异常: {e}")
            try:
                await self._send_error(writer, 500, f"Internal Server Error: {e}")
            except:
                pass
        finally:
            try:
                await writer.drain()
                writer.close()
                await writer.wait_closed()
            except:
                pass
    
    async def _handle_get(self, path: str, query_params: dict, writer: asyncio.StreamWriter):
        """处理 GET 请求"""
        if path.startswith('/static/'):
            await self._handle_static(path, writer)
            return
        
        routes = {
            '/': self._handle_index,
            '/query': self._handle_query,
            '/batch': self._handle_batch,
            '/health': self._handle_health,
            '/clear-cache': self._handle_clear_cache,
            '/stats': self._handle_stats,
            '/reload': self._handle_reload,
        }
        
        handler = routes.get(path)
        if handler:
            await handler(query_params, writer)
        else:
            await self._send_error(writer, 404, "Not Found")
    
    async def _handle_post(self, path: str, body: bytes, writer: asyncio.StreamWriter):
        """处理 POST 请求"""
        if path == '/batch':
            await self._handle_batch_post(body, writer)
        else:
            await self._send_error(writer, 404, "Not Found")
    
    async def _handle_index(self, params: dict, writer: asyncio.StreamWriter):
        """返回前端页面"""
        context = {
            'version': Config.APP_VERSION,
            'timestamp': int(time.time())
        }
        html = self.template_engine.render('index.html', context)
        html_bytes = html.encode('utf-8')
        
        await self._send_response(
            writer, 200, html_bytes, 
            content_type='text/html; charset=utf-8',
            cache_control='no-cache, no-store, must-revalidate, max-age=0'
        )
    
    async def _handle_static(self, path: str, writer: asyncio.StreamWriter):
        """处理静态文件"""
        normalized = os.path.normpath(path)
        if '..' in normalized or normalized.startswith('/static/../'):
            await self._send_error(writer, 403, "Forbidden")
            return
        
        file_data = self.static_manager.get(path)
        if file_data is None:
            await self._send_error(writer, 404, "File not found")
            return
        
        await self._send_response(
            writer, 200, file_data['content'],
            content_type=file_data['content_type'],
            cache_control='public, max-age=3600',
            extra_headers={
                'Content-Length': str(file_data['size']),
                'Last-Modified': f"{int(file_data['last_modified'])}"
            }
        )
    
    async def _handle_reload(self, params: dict, writer: asyncio.StreamWriter):
        """重新加载模板和静态文件"""
        self.template_engine.reload()
        self.static_manager.reload()
        
        await self._send_json(writer, {
            "success": True,
            "message": "模板和静态文件已重新加载"
        }, 200)
    
    async def _handle_query(self, params: dict, writer: asyncio.StreamWriter):
        """处理单个查询"""
        host = params.get('host', ['127.0.0.1'])[0]
        port_str = params.get('port', ['25565'])[0]
        try:
            port = int(port_str)
        except ValueError:
            await self._send_json(writer, {"error": "端口号必须为数字!"}, 400)
            return
        
        result = await self.pinger_pool.query_single(host, port)
        await self._send_json(writer, result, 200)
    
    async def _handle_batch(self, params: dict, writer: asyncio.StreamWriter):
        """处理批量查询（GET）"""
        hosts_str = params.get('hosts', [''])[0]
        if not hosts_str:
            await self._send_json(writer, {"error": "hosts 参数不能为空"}, 400)
            return
        
        servers = []
        for item in hosts_str.split(';'):
            item = item.strip()
            if not item:
                continue
            parts = item.split(',')
            host = parts[0].strip()
            port = int(parts[1].strip()) if len(parts) > 1 and parts[1].strip() else 25565
            servers.append({"host": host, "port": port})
        
        if not servers:
            await self._send_json(writer, {"error": "没有有效的服务器配置"}, 400)
            return
        
        start_time = time.time()
        results = await self.pinger_pool.query_batch(servers)
        elapsed = time.time() - start_time
        
        await self._send_json(writer, {
            "success": True,
            "total": len(results),
            "time": f"{elapsed:.2f}s",
            "results": results
        }, 200)
    
    async def _handle_health(self, params: dict, writer: asyncio.StreamWriter):
        """健康检查"""
        stats = self.pinger_pool.get_stats()
        await self._send_json(writer, {
            "status": "ok",
            "version": Config.APP_VERSION,
            "timestamp": int(time.time()),
            **stats
        }, 200)
    
    async def _handle_stats(self, params: dict, writer: asyncio.StreamWriter):
        """获取统计信息"""
        stats = self.pinger_pool.get_stats()
        stats['uptime'] = int(time.time() - self._start_time)
        await self._send_json(writer, stats, 200)
    
    async def _handle_clear_cache(self, params: dict, writer: asyncio.StreamWriter):
        """清理缓存"""
        host = params.get('host', [None])[0]
        port_str = params.get('port', [None])[0]
        port = int(port_str) if port_str else None
        
        self.pinger_pool.clear_cache(host, port)
        await self._send_json(writer, {
            "success": True,
            "message": f"缓存已清理" + (f" (host={host}, port={port})" if host else "")
        }, 200)
    
    async def _handle_batch_post(self, body: bytes, writer: asyncio.StreamWriter):
        """处理 POST 批量查询"""
        if len(body) > 1024 * 1024:
            await self._send_json(writer, {"error": "请求体过大"}, 413)
            return
        
        try:
            data = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            await self._send_json(writer, {"error": f"无效的 JSON: {e}"}, 400)
            return
        
        servers = data.get('servers', [])
        if not servers:
            await self._send_json(writer, {"error": "servers 数组不能为空"}, 400)
            return
        
        if not isinstance(servers, list):
            await self._send_json(writer, {"error": "servers 必须是数组"}, 400)
            return
        
        if len(servers) > 1000:
            await self._send_json(writer, {"error": "批量查询最多支持 1000 个服务器"}, 400)
            return
        
        start_time = time.time()
        results = await self.pinger_pool.query_batch(servers)
        elapsed = time.time() - start_time
        
        await self._send_json(writer, {
            "success": True,
            "total": len(results),
            "time": f"{elapsed:.2f}s",
            "results": results
        }, 200)
    
    async def _send_response(self, writer: asyncio.StreamWriter, status: int, 
                            body: bytes, content_type: str = 'text/html; charset=utf-8',
                            cache_control: str = 'no-cache, no-store, must-revalidate',
                            extra_headers: dict = None):
        """发送 HTTP 响应"""
        status_text = {
            200: 'OK', 302: 'Found', 400: 'Bad Request', 
            404: 'Not Found', 405: 'Method Not Allowed',
            408: 'Request Timeout', 413: 'Payload Too Large', 
            500: 'Internal Server Error'
        }
        
        headers = [
            f"HTTP/1.1 {status} {status_text.get(status, 'Unknown')}",
            f"Content-Type: {content_type}",
            f"Content-Length: {len(body)}",
            f"Access-Control-Allow-Origin: *",
            f"Cache-Control: {cache_control}",
        ]
        
        if 'no-cache' in cache_control:
            headers.append("Pragma: no-cache")
            headers.append("Expires: 0")
        
        if extra_headers:
            for key, value in extra_headers.items():
                headers.append(f"{key}: {value}")
        
        response = '\r\n'.join(headers) + '\r\n\r\n'
        writer.write(response.encode('utf-8'))
        writer.write(body)
    
    async def _send_json(self, writer: asyncio.StreamWriter, data: Any, status: int = 200):
        """发送 JSON 响应"""
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        await self._send_response(
            writer, status, body, 
            content_type='application/json; charset=utf-8',
            cache_control='no-cache, no-store, must-revalidate'
        )
    
    async def _send_error(self, writer: asyncio.StreamWriter, status: int, message: str):
        """发送错误响应"""
        await self._send_json(writer, {"error": message}, status)
    
    async def start(self):
        """启动服务器"""
        server = await asyncio.start_server(
            self.handle_request,
            self.host,
            self.port,
            backlog=1024,
            reuse_address=True
        )
        
        addr = server.sockets[0].getsockname()
        logger.info(f" 服务器启动于 http://{self.host}:{self.port}")
        logger.info(f"   - 版本: {Config.APP_VERSION}")
        logger.info(f"   - 最大并发连接: {self.pinger_pool.max_workers}")
        logger.info(f"   - 缓存 TTL: {Config.CACHE_TTL}s")
        logger.info(f"   - DNS 缓存: {Config.DNS_CACHE_SIZE} 条, TTL {Config.DNS_CACHE_TTL}s")
        logger.info(f"   - 模板已加载: {len(self.template_engine._templates)} 个")
        logger.info(f"   - 静态文件已加载: {len(self.static_manager._files)} 个")
        
        async with server:
            await server.serve_forever()
    
    def shutdown(self):
        """关闭服务器"""
        logger.info(" 服务器正在关闭...")
        self.pinger_pool.shutdown()


# ==================== 主函数 ====================
def main():
    """主函数（同步入口）"""
    import argparse
    
    parser = argparse.ArgumentParser(description='Minecraft 服务器查询服务 (Async)')
    parser.add_argument('--host', default=Config.HOST, help='监听地址')
    parser.add_argument('--port', type=int, default=Config.PORT, help='监听端口')
    parser.add_argument('--workers', type=int, default=Config.MAX_WORKERS, help='最大并发数')
    parser.add_argument('--no-cache', action='store_true', help='禁用缓存')
    parser.add_argument('--static-dir', default=Config.STATIC_DIR, help='静态文件目录')
    parser.add_argument('--template-dir', default=Config.TEMPLATE_DIR, help='模板文件目录')
    args = parser.parse_args()
    
    if args.no_cache:
        Config.CACHE_TTL = 0
    if args.static_dir:
        Config.STATIC_DIR = args.static_dir
    if args.template_dir:
        Config.TEMPLATE_DIR = args.template_dir
    
    server = AsyncMinecraftQueryServer(args.host, args.port, args.workers)
    
    try:
        asyncio.run(server.start())
    except KeyboardInterrupt:
        print("\n 用户中断，正在关闭...")
        server.shutdown()
    except Exception as e:
        logger.error(f"服务器异常: {e}")
        server.shutdown()
    finally:
        logger.info(" 服务器已关闭")


if __name__ == '__main__':
    asyncio.run(main())
