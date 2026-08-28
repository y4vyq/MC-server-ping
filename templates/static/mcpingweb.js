// ==================== 常量 ====================
const DB_NAME = 'mc_server_panel';
const DB_VERSION = 2;
const STORE_SERVERS = 'servers';
const STORE_FAVICONS = 'favicons';
const STORE_HISTORY = 'server_history';
const API_BASE = '/';
const CACHE_DURATION = 5000;
const QUERY_TIMEOUT = 3000;

const PING_GOOD = 100;
const PING_MEDIUM = 200;

// ==================== DOM 元素 ====================
const sidebar = document.getElementById('sidebar');
const toggleSidebar = document.getElementById('toggleSidebar');
const toggleSidebarMain = document.getElementById('toggleSidebarMain');
const serverListEl = document.getElementById('serverList');
const mainBody = document.getElementById('mainBody');
const mainTitle = document.getElementById('mainTitle');
const copyToast = document.getElementById('copyToast');

const addModalOverlay = document.getElementById('addModalOverlay');
const inputName = document.getElementById('inputName');
const inputHost = document.getElementById('inputHost');
const errorMsg = document.getElementById('errorMsg');
const btnAdd = document.getElementById('btnAdd');
const btnSave = document.getElementById('btnSave');
const btnCancelAdd = document.getElementById('btnCancelAdd');

const deleteModalOverlay = document.getElementById('deleteModalOverlay');
const deleteServerName = document.getElementById('deleteServerName');
const btnCancelDelete = document.getElementById('btnCancelDelete');
const btnConfirmDelete = document.getElementById('btnConfirmDelete');

// ==================== 状态 ====================
let servers = [];
let activeServerId = null;
let serverCache = {};
let copyToastTimer = null;
let pendingDeleteId = null;
let db = null;
let blobUrlMap = {};
let historyCache = {};
let refreshInterval = null;
let isLoadingDetail = false;

// ==================== 安全 HTML 工具函数 ====================
function safeText(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

// 只允许白名单内的 HTML 标签：<span> 和其 class
const ALLOWED_TAGS = ['span'];
const ALLOWED_CLASSES = [
    'mc-color-0', 'mc-color-1', 'mc-color-2', 'mc-color-3', 'mc-color-4',
    'mc-color-5', 'mc-color-6', 'mc-color-7', 'mc-color-8', 'mc-color-9',
    'mc-color-a', 'mc-color-b', 'mc-color-c', 'mc-color-d', 'mc-color-e', 'mc-color-f',
    'mc-bold', 'mc-italic', 'mc-underline', 'mc-strikethrough', 'mc-obfuscated',
    'motd-line', 'player-name'
];

function sanitizeHtml(html) {
    const template = document.createElement('template');
    template.innerHTML = html;
    
    function cleanNode(node) {
        if (node.nodeType === Node.TEXT_NODE) {
            return;
        }
        if (node.nodeType === Node.ELEMENT_NODE) {
            if (!ALLOWED_TAGS.includes(node.tagName.toLowerCase())) {
                node.replaceWith(document.createTextNode(node.textContent));
                return;
            }
            if (node.hasAttribute('class')) {
                const classes = node.getAttribute('class').split(' ').filter(c => ALLOWED_CLASSES.includes(c));
                if (classes.length > 0) {
                    node.setAttribute('class', classes.join(' '));
                } else {
                    node.removeAttribute('class');
                }
            }
            const attrs = node.getAttributeNames();
            for (const attr of attrs) {
                if (attr !== 'class') {
                    node.removeAttribute(attr);
                }
            }
            Array.from(node.childNodes).forEach(cleanNode);
        }
    }

    Array.from(template.content.childNodes).forEach(cleanNode);
    return template.innerHTML;
}

// ==================== IndexedDB 数据库 ====================
function openDB() {
    return new Promise((resolve, reject) => {
        const request = indexedDB.open(DB_NAME, DB_VERSION);

        request.onupgradeneeded = (event) => {
            const database = event.target.result;
            if (!database.objectStoreNames.contains(STORE_SERVERS)) {
                database.createObjectStore(STORE_SERVERS, { keyPath: 'id' });
            }
            if (!database.objectStoreNames.contains(STORE_FAVICONS)) {
                database.createObjectStore(STORE_FAVICONS, { keyPath: 'serverId' });
            }
            if (!database.objectStoreNames.contains(STORE_HISTORY)) {
                database.createObjectStore(STORE_HISTORY, { keyPath: 'serverId' });
            }
        };

        request.onsuccess = (event) => {
            db = event.target.result;
            resolve(db);
        };

        request.onerror = (event) => {
            console.error('IndexedDB 打开失败:', event.target.error);
            reject(event.target.error);
        };
    });
}

// ==================== Servers CRUD ====================
function getAllServersFromDB() {
    return new Promise((resolve, reject) => {
        if (!db) { resolve([]); return; }
        const transaction = db.transaction([STORE_SERVERS], 'readonly');
        const store = transaction.objectStore(STORE_SERVERS);
        const request = store.getAll();
        request.onsuccess = () => resolve(request.result || []);
        request.onerror = () => { console.error('读取服务器列表失败:', request.error); resolve([]); };
    });
}

function addServerToDB(server) {
    return new Promise((resolve, reject) => {
        if (!db) { resolve(); return; }
        const transaction = db.transaction([STORE_SERVERS], 'readwrite');
        const store = transaction.objectStore(STORE_SERVERS);
        const request = store.add(server);
        request.onsuccess = () => resolve();
        request.onerror = () => { console.error('添加服务器失败:', request.error); resolve(); };
    });
}

function deleteServerFromDB(id) {
    return new Promise((resolve, reject) => {
        if (!db) { resolve(); return; }
        const transaction = db.transaction([STORE_SERVERS, STORE_FAVICONS, STORE_HISTORY], 'readwrite');
        const serverStore = transaction.objectStore(STORE_SERVERS);
        const faviconStore = transaction.objectStore(STORE_FAVICONS);
        const historyStore = transaction.objectStore(STORE_HISTORY);
        serverStore.delete(id);
        faviconStore.delete(id);
        historyStore.delete(id);
        if (blobUrlMap[id]) {
            revokeFaviconObjectURL(blobUrlMap[id]);
            delete blobUrlMap[id];
        }
        delete historyCache[id];
        transaction.oncomplete = () => resolve();
        transaction.onerror = () => { console.error('删除服务器失败:', transaction.error); resolve(); };
    });
}

// ==================== Favicons CRUD ====================
function getFaviconFromDB(serverId) {
    return new Promise((resolve, reject) => {
        if (!db) { resolve(null); return; }
        const transaction = db.transaction([STORE_FAVICONS], 'readonly');
        const store = transaction.objectStore(STORE_FAVICONS);
        const request = store.get(serverId);
        request.onsuccess = () => resolve(request.result || null);
        request.onerror = () => { console.error('读取图标失败:', request.error); resolve(null); };
    });
}

function getAllFaviconsFromDB(serverIds) {
    return new Promise((resolve, reject) => {
        if (!db || serverIds.length === 0) { resolve({}); return; }
        const transaction = db.transaction([STORE_FAVICONS], 'readonly');
        const store = transaction.objectStore(STORE_FAVICONS);
        const results = {};
        let completed = 0;

        for (const id of serverIds) {
            const request = store.get(id);
            request.onsuccess = () => {
                if (request.result) results[id] = request.result;
                completed++;
                if (completed === serverIds.length) resolve(results);
            };
            request.onerror = () => {
                completed++;
                if (completed === serverIds.length) resolve(results);
            };
        }
    });
}

function saveFaviconToDB(serverId, base64Data) {
    return new Promise((resolve, reject) => {
        if (!db || !base64Data) { resolve(); return; }
        if (!base64Data.startsWith('data:image/')) {
            console.warn('无效的 favicon 数据格式');
            resolve();
            return;
        }
        let blobData = null;
        try {
            const parts = base64Data.split(',');
            if (parts.length === 2) {
                const mimeMatch = parts[0].match(/:(.*?);/);
                const mimeType = mimeMatch ? mimeMatch[1] : 'image/png';
                const binaryStr = atob(parts[1]);
                const bytes = new Uint8Array(binaryStr.length);
                for (let i = 0; i < binaryStr.length; i++) {
                    bytes[i] = binaryStr.charCodeAt(i);
                }
                blobData = new Blob([bytes], { type: mimeType });
            }
        } catch (e) {
            console.error('解析 favicon base64 失败:', e);
            resolve();
            return;
        }

        if (!blobData) { resolve(); return; }

        const transaction = db.transaction([STORE_FAVICONS], 'readwrite');
        const store = transaction.objectStore(STORE_FAVICONS);
        const record = { serverId: serverId, data: blobData, mimeType: blobData.type };
        const request = store.put(record);
        request.onsuccess = () => resolve();
        request.onerror = () => { console.error('保存图标失败:', request.error); resolve(); };
    });
}

function getFaviconObjectURL(blobData, mimeType) {
    if (!blobData) return null;
    if (blobData instanceof Blob) {
        return URL.createObjectURL(blobData);
    }
    const blob = new Blob([blobData], { type: mimeType || 'image/png' });
    return URL.createObjectURL(blob);
}

function revokeFaviconObjectURL(url) {
    if (url && url.startsWith('blob:')) {
        URL.revokeObjectURL(url);
    }
}

// ==================== 历史数据缓存 ====================
function getHistoryFromDB(serverId) {
    return new Promise((resolve, reject) => {
        if (!db) { resolve(null); return; }
        const transaction = db.transaction([STORE_HISTORY], 'readonly');
        const store = transaction.objectStore(STORE_HISTORY);
        const request = store.get(serverId);
        request.onsuccess = () => resolve(request.result || null);
        request.onerror = () => resolve(null);
    });
}

function saveHistoryToDB(serverId, historyData) {
    return new Promise((resolve, reject) => {
        if (!db) { resolve(); return; }
        const transaction = db.transaction([STORE_HISTORY], 'readwrite');
        const store = transaction.objectStore(STORE_HISTORY);
        const record = { serverId: serverId, ...historyData };
        const request = store.put(record);
        request.onsuccess = () => resolve();
        request.onerror = () => resolve();
    });
}

async function getCachedHistory(serverId) {
    if (historyCache[serverId]) return historyCache[serverId];
    const data = await getHistoryFromDB(serverId);
    if (data) {
        historyCache[serverId] = data;
    }
    return data;
}

// ==================== 工具函数 ====================
function generateId() {
    const array = new Uint32Array(4);
    crypto.getRandomValues(array);
    return 'srv_' + Date.now() + '_' + Array.from(array, dec => dec.toString(36)).join('');
}

function isValidIPv4(str) {
    const ipv4Regex = /^(\d{1,3}\.){3}\d{1,3}$/;
    if (!ipv4Regex.test(str)) return false;
    const parts = str.split('.').map(Number);
    return parts.every(part => part >= 0 && part <= 255);
}

function isValidIPv6(str) {
    if (!str.includes(':')) return false;
    const ipv6Regex = /^[0-9a-fA-F:]+(\.[0-9]{1,3}){0,3}$/;
    if (!ipv6Regex.test(str)) return false;
    const doubleColonCount = (str.match(/::/g) || []).length;
    if (doubleColonCount > 1) return false;
    if (str.includes('.')) {
        const lastColon = str.lastIndexOf(':');
        const ipv4Part = str.substring(lastColon + 1);
        if (!isValidIPv4(ipv4Part)) return false;
    }
    return true;
}

function isValidHostname(str) {
    const hostnameRegex = /^[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*$/;
    return hostnameRegex.test(str);
}

function parseHostPort(input) {
    const trimmed = input.trim();
    if (!trimmed) return null;

    // 1. 方括号形式：[IPv6]:port 或 [IPv6]
    if (trimmed.startsWith('[')) {
        const closingBracket = trimmed.indexOf(']');
        if (closingBracket === -1) return null;
        const host = trimmed.substring(1, closingBracket);
        if (!isValidIPv6(host)) return null;
        let port = 25565;
        const rest = trimmed.substring(closingBracket + 1);
        if (rest.startsWith(':')) {
            const portStr = rest.substring(1);
            if (!/^\d+$/.test(portStr)) return null;
            port = parseInt(portStr, 10);
            if (port < 1 || port > 65535) return null;
        } else if (rest !== '') {
            return null;
        }
        return { host, port };
    }

    // 2. 不带方括号但包含多个冒号的可能是 IPv6（或 IPv6:port）
    const colonCount = (trimmed.match(/:/g) || []).length;
    if (colonCount > 1) {
        const lastColon = trimmed.lastIndexOf(':');
        const possiblePort = trimmed.substring(lastColon + 1);
        if (/^\d+$/.test(possiblePort)) {
            const host = trimmed.substring(0, lastColon);
            const port = parseInt(possiblePort, 10);
            if (isValidIPv6(host) && port >= 1 && port <= 65535) {
                return { host, port };
            }
        }
        if (isValidIPv6(trimmed)) {
            return { host: trimmed, port: 25565 };
        }
        return null;
    }

    // 3. 单个冒号：可能是域名:端口 或 IPv4:端口
    if (colonCount === 1) {
        const lastColon = trimmed.lastIndexOf(':');
        const host = trimmed.substring(0, lastColon);
        const portStr = trimmed.substring(lastColon + 1);
        if (!/^\d+$/.test(portStr)) return null;
        const port = parseInt(portStr, 10);
        if (port < 1 || port > 65535) return null;
        if (isValidHostname(host) || isValidIPv4(host)) {
            return { host, port };
        }
        return null;
    }

    // 4. 无冒号：域名或 IPv4 或 IPv6（不可能，但保留）
    if (isValidHostname(trimmed) || isValidIPv4(trimmed) || isValidIPv6(trimmed)) {
        return { host: trimmed, port: 25565 };
    }
    return null;
}

function getCacheKey(host, port) {
    return `${host}:${port}`;
}

function isCacheValid(cacheEntry) {
    return cacheEntry && (Date.now() - cacheEntry.timestamp) < CACHE_DURATION;
}

function getDisplayAddress(host, port) {
    if (isValidIPv6(host)) {
        return port === 25565 ? host : `[${host}]:${port}`;
    }
    return port === 25565 ? host : `${host}:${port}`;
}

function getPingClass(ping) {
    if (ping < 0) return { class: 'offline', label: '超时' };
    if (ping <= PING_GOOD) return { class: 'ping-good', label: '优秀' };
    if (ping <= PING_MEDIUM) return { class: 'ping-medium', label: '一般' };
    return { class: 'ping-bad', label: '较高' };
}

function getPingDisplayHtml(ping) {
    if (ping < 0) {
        return '<span class="stat-value offline">?</span>';
    }

    const pingInfo = getPingClass(ping);
    const barsHtml = `
        <span class="ping-bars">
            <span class="ping-bar"></span>
            <span class="ping-bar"></span>
            <span class="ping-bar"></span>
            <span class="ping-bar"></span>
        </span>`;

    return `
        <span class="ping-indicator ${pingInfo.class}">
            <span class="stat-value ${pingInfo.class}">${ping}ms</span>
            ${barsHtml}
        </span>`;
}

// ==================== Minecraft 颜色代码解析 ====================
function parseMinecraftColorsInternal(text) {
    if (!text) return '';

    const colorMap = {
        '0': 'mc-color-0', '1': 'mc-color-1', '2': 'mc-color-2', '3': 'mc-color-3',
        '4': 'mc-color-4', '5': 'mc-color-5', '6': 'mc-color-6', '7': 'mc-color-7',
        '8': 'mc-color-8', '9': 'mc-color-9', 'a': 'mc-color-a', 'b': 'mc-color-b',
        'c': 'mc-color-c', 'd': 'mc-color-d', 'e': 'mc-color-e', 'f': 'mc-color-f'
    };

    const formatMap = {
        'l': 'mc-bold', 'o': 'mc-italic', 'n': 'mc-underline',
        'm': 'mc-strikethrough', 'k': 'mc-obfuscated'
    };

    let result = '';
    let spans = [];

    let i = 0;
    while (i < text.length) {
        if (text[i] === '\u00A7' || text[i] === '\u00a7') {
            if (i + 1 >= text.length) { i++; continue; }
            const code = text[i + 1].toLowerCase();
            if (code === 'r') {
                while (spans.length > 0) { result += '</span>'; spans.pop(); }
            } else if (colorMap[code]) {
                while (spans.length > 0) { result += '</span>'; spans.pop(); }
                result += `<span class="${colorMap[code]}">`;
                spans.push(colorMap[code]);
            } else if (formatMap[code]) {
                const formatClass = formatMap[code];
                result += `<span class="${formatClass}">`;
                spans.push(formatClass);
            }
            i += 2;
        } else {
            result += text[i];
            i++;
        }
    }
    while (spans.length > 0) { result += '</span>'; spans.pop(); }
    return result;
}

function parseMinecraftColors(text) {
    const escaped = escapeHtml(text);
    return parseMinecraftColorsInternal(escaped);
}

// ==================== MOTD 解析 ====================
function parseMOTD(description) {
    if (!description) return '';
    if (typeof description === 'string') {
        try {
            if (description.trim().startsWith('{') || description.trim().startsWith('[')) {
                const parsed = JSON.parse(description);
                return sanitizeHtml(parseMOTDFromJSON(parsed));
            }
        } catch (e) {}
    } else if (typeof description === 'object') {
        return sanitizeHtml(parseMOTDFromJSON(description));
    }
    const lines = description.split('\n');
    return sanitizeHtml(lines.map(line => {
        const parsed = parseMinecraftColors(line);
        return `<span class="motd-line">${parsed || '&nbsp;'}</span>`;
    }).join(''));
}

function parseMOTDFromJSON(component) {
    if (!component) return '';
    if (typeof component === 'string') return parseMinecraftColors(component);
    if (Array.isArray(component)) return component.map(item => parseMOTDFromJSON(item)).join('');
    if (typeof component === 'object') {
        let text = '';
        if (component.text !== undefined) {
            text = escapeHtml(String(component.text));
        } else if (component.translate !== undefined) {
            text = escapeHtml(String(component.translate));
            if (component.with && Array.isArray(component.with)) {
                const args = component.with.map(w => {
                    if (typeof w === 'string') return escapeHtml(w);
                    if (w && w.text) return escapeHtml(w.text);
                    return '';
                }).join(', ');
                text += `(${escapeHtml(args)})`;
            }
        } else if (component.extra) {
            return parseMOTDFromJSON(component.extra);
        }
        let classes = [];
        if (component.color) {
            const validColors = ['0','1','2','3','4','5','6','7','8','9','a','b','c','d','e','f'];
            if (validColors.includes(component.color)) classes.push(`mc-color-${component.color}`);
        }
        if (component.bold) classes.push('mc-bold');
        if (component.italic) classes.push('mc-italic');
        if (component.underlined) classes.push('mc-underline');
        if (component.strikethrough) classes.push('mc-strikethrough');

        const lines = text.split('\n');
        let result = lines.map(line => {
            const parsedLine = parseMinecraftColorsInternal(line);
            const content = parsedLine || '&nbsp;';
            if (classes.length > 0) return `<span class="${classes.join(' ')}">${content}</span>`;
            return content;
        }).join('');

        if (component.extra) result += parseMOTDFromJSON(component.extra);

        const finalLines = result.split('\n');
        if (finalLines.length > 1) {
            return finalLines.map(l => `<span class="motd-line">${l || '&nbsp;'}</span>`).join('');
        }
        return `<span class="motd-line">${result || '&nbsp;'}</span>`;
    }
    return '';
}

async function copyToClipboard(text) {
    try {
        await navigator.clipboard.writeText(text);
        showCopyToast();
    } catch (err) {
        const textarea = document.createElement('textarea');
        textarea.value = text;
        textarea.style.position = 'fixed';
        textarea.style.opacity = '0';
        document.body.appendChild(textarea);
        textarea.select();
        try { document.execCommand('copy'); showCopyToast(); } catch (e) {}
        document.body.removeChild(textarea);
    }
}

function showCopyToast() {
    if (copyToastTimer) clearTimeout(copyToastTimer);
    copyToast.classList.add('show');
    copyToastTimer = setTimeout(() => { copyToast.classList.remove('show'); }, 2000);
}

// ==================== 弹窗管理 ====================
function openModal(overlay) { overlay.classList.add('show'); }
function closeModal(overlay) { overlay.classList.remove('show'); }

function openAddModal() {
    inputName.value = '';
    inputHost.value = '';
    errorMsg.style.display = 'none';
    openModal(addModalOverlay);
    setTimeout(() => inputHost.focus(), 100);
}

function closeAddModal() { closeModal(addModalOverlay); }

function openDeleteModal(serverId) {
    const server = servers.find(s => s.id === serverId);
    if (!server) return;
    pendingDeleteId = serverId;
    deleteServerName.textContent = server.customName || server.host;
    openModal(deleteModalOverlay);
}

function closeDeleteModal() { closeModal(deleteModalOverlay); pendingDeleteId = null; }

async function confirmDelete() {
    if (!pendingDeleteId) return;
    await deleteServer(pendingDeleteId);
    closeDeleteModal();
    await renderServerList();
    renderMainContent();
}

// ==================== 数据管理 ====================
async function loadServers() {
    try {
        const storedServers = await getAllServersFromDB();
        if (storedServers.length > 0) {
            servers = storedServers.map(s => ({
                id: s.id || generateId(),
                customName: s.customName || '',
                host: s.host || '',
                port: s.port || 25565
            }));
        } else {
            servers = [
                { id: generateId(), customName: 'Hypixel', host: 'mc.hypixel.net', port: 25565 },
                { id: generateId(), customName: '2B2T', host: '2b2t.org', port: 25565 }
            ];
            await saveAllServers();
        }
    } catch (e) {
        console.error('加载服务器列表失败:', e);
        servers = [];
    }
}

async function saveAllServers() {
    if (!db) return;
    const transaction = db.transaction([STORE_SERVERS], 'readwrite');
    const store = transaction.objectStore(STORE_SERVERS);
    await new Promise((resolve) => { const r = store.clear(); r.onsuccess = resolve; r.onerror = resolve; });
    for (const server of servers) {
        await new Promise((resolve) => { const r = store.add(server); r.onsuccess = resolve; r.onerror = resolve; });
    }
}

async function addServer(customName, hostPort) {
    const parsed = parseHostPort(hostPort);
    if (!parsed) return false;
    const server = {
        id: generateId(),
        customName: customName.trim() || parsed.host,
        host: parsed.host,
        port: parsed.port
    };
    servers.push(server);
    await addServerToDB(server);
    return server;
}

async function deleteServer(id) {
    servers = servers.filter(s => s.id !== id);
    await deleteServerFromDB(id);
    if (activeServerId === id) {
        activeServerId = null;
        renderMainContent();
    }
}

// ==================== API 调用 ====================
async function queryServer(host, port) {
    const cacheKey = getCacheKey(host, port);
    if (isCacheValid(serverCache[cacheKey])) {
        return serverCache[cacheKey].data;
    }
    try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), QUERY_TIMEOUT);
        const url = `${API_BASE}query?host=${encodeURIComponent(host)}&port=${port}`;
        const response = await fetch(url, { signal: controller.signal });
        clearTimeout(timeoutId);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        serverCache[cacheKey] = { data, timestamp: Date.now() };
        return data;
    } catch (error) {
        const fallbackData = {
            success: false,
            description: error.name === 'AbortError' ? '\u00a7c查询超时' : '\u00a7c查询失败',
            online_players: 0, max_players: 0, ping: -1,
            favicon: null, version_name: '', player_sample: []
        };
        serverCache[cacheKey] = { data: fallbackData, timestamp: Date.now() - CACHE_DURATION + 2000 };
        return fallbackData;
    }
}

// ==================== 渲染 ====================
function showSkeleton() {
    return `
        <div class="detail-card" id="detailCard">
            <div style="text-align:center;padding:10px 0">
                <div class="skeleton skeleton-icon"></div>
                <div class="skeleton skeleton-text" style="width:60%;"></div>
                <div class="skeleton skeleton-text-sm" style="width:40%;"></div>
                <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:24px;">
                    <div class="skeleton" style="height:80px;border-radius:12px;"></div>
                    <div class="skeleton" style="height:80px;border-radius:12px;"></div>
                    <div class="skeleton" style="height:80px;border-radius:12px;"></div>
                    <div class="skeleton" style="height:80px;border-radius:12px;"></div>
                </div>
            </div>
        </div>`;
}

async function renderServerList() {
    if (servers.length === 0) {
        serverListEl.innerHTML = `
            <div style="text-align:center;padding:32px 16px;color:var(--text-secondary)">
                <div style="width:48px;height:48px;margin:0 auto 12px;border:2px dashed var(--border);border-radius:8px;display:flex;align-items:center;justify-content:center;font-size:20px;">+</div>
                <div style="font-size:13px">还没有添加服务器</div>
            </div>`;
        return;
    }

    const serverIds = servers.map(s => s.id);
    const faviconMap = await getAllFaviconsFromDB(serverIds);

    let html = '';
    for (const s of servers) {
        const faviconData = faviconMap[s.id];
        let iconHtml;
        if (faviconData) {
            if (blobUrlMap[s.id]) revokeFaviconObjectURL(blobUrlMap[s.id]);
            const url = getFaviconObjectURL(faviconData.data, faviconData.mimeType);
            blobUrlMap[s.id] = url;
            iconHtml = `<img class="server-icon-mini" id="mini-icon-${s.id}" src="${url}" alt="图标">`;
        } else {
            iconHtml = `<div class="server-icon-mini placeholder-mini" id="mini-icon-${s.id}">MC</div>`;
        }
        html += `
            <div class="server-item ${activeServerId === s.id ? 'active' : ''}"
                 data-id="${s.id}"
                 onclick="selectServer('${s.id}')">
                ${iconHtml}
                <div class="server-info">
                    <div class="server-name">${escapeHtml(s.customName || s.host)}</div>
                    <div class="server-host">${escapeHtml(getDisplayAddress(s.host, s.port))}</div>
                </div>
                <button class="btn-delete"
                        onclick="event.stopPropagation(); openDeleteModal('${s.id}')"
                        title="删除服务器">&times;</button>
            </div>`;
    }
    serverListEl.innerHTML = html;

    for (const s of servers) {
        const data = await queryServer(s.host, s.port);
        updateSidebarIconStatus(s.id, data);
    }
}

function updateSidebarIconStatus(serverId, data) {
    const icon = document.getElementById(`mini-icon-${serverId}`);
    if (!icon) return;

    icon.classList.remove('loading-icon', 'offline-icon');

    if (data && data.success) {
        const pingInfo = getPingClass(data.ping);
        icon.title = `${data.online_players}/${data.max_players} 在线 - ${data.ping}ms (${pingInfo.label})`;
    } else {
        icon.classList.add('offline-icon');
        icon.title = '无法连接';
    }
}

function renderMainContent() {
    if (!activeServerId) {
        mainTitle.textContent = 'Minecraft 服务器状态';
        mainBody.innerHTML = `
            <div class="empty-state">
                <div class="empty-icon">@-@</div>
                <h3>选择一个服务器</h3>
                <p>从左侧列表中选择一个服务器<br>查看详细状态信息</p>
            </div>`;
        return;
    }
    const server = servers.find(s => s.id === activeServerId);
    if (!server) { activeServerId = null; renderMainContent(); return; }
    mainTitle.textContent = server.customName || server.host;

    mainBody.innerHTML = showSkeleton();
    loadServerDetail(server);
}

async function loadServerDetail(server) {
    if (isLoadingDetail) return;
    isLoadingDetail = true;

    try {
        const [data, history] = await Promise.all([
            queryServer(server.host, server.port),
            getCachedHistory(server.id)
        ]);

        updateSidebarIconStatus(server.id, data);

        if (data.success) {
            const historyData = {
                max_players: data.max_players,
                version_name: escapeHtml(data.version_name || ''),
                last_online: Date.now()
            };
            await saveHistoryToDB(server.id, historyData);
            historyCache[server.id] = historyData;

            if (data.favicon) {
                await saveFaviconToDB(server.id, data.favicon);
                const miniIcon = document.getElementById(`mini-icon-${server.id}`);
                if (miniIcon) {
                    const faviconData = await getFaviconFromDB(server.id);
                    if (faviconData) {
                        const url = getFaviconObjectURL(faviconData.data, faviconData.mimeType);
                        if (blobUrlMap[server.id]) revokeFaviconObjectURL(blobUrlMap[server.id]);
                        blobUrlMap[server.id] = url;

                        if (miniIcon.tagName === 'IMG') {
                            miniIcon.src = url;
                        } else {
                            const classes = miniIcon.className.replace('placeholder-mini', '');
                            miniIcon.outerHTML = `<img class="server-icon-mini ${classes}" id="mini-icon-${server.id}" src="${url}" alt="图标">`;
                            updateSidebarIconStatus(server.id, data);
                        }
                    }
                }
            }
        }

        const detailCard = document.getElementById('detailCard');
        if (!detailCard) return;

        const isOnline = data.success;

        let faviconHtml;
        const favData = await getFaviconFromDB(server.id);
        if (favData) {
            const url = getFaviconObjectURL(favData.data, favData.mimeType);
            const offlineClass = isOnline ? '' : 'offline-icon';
            faviconHtml = `<img src="${url}" class="server-icon ${offlineClass}" alt="服务器图标">`;
        } else {
            faviconHtml = '<div class="server-icon placeholder"></div>';
        }

        let motdHtml;
        let motdClass = '';
        if (isOnline && data.description) {
            motdHtml = parseMOTD(data.description);
        } else if (!isOnline && history && history.last_online) {
            motdHtml = '<span class="motd-line" style="color:var(--text-secondary)">服务器离线</span>';
            motdClass = 'offline-motd';
        } else {
            motdHtml = '<span class="motd-line" style="color:var(--text-secondary)">无法获取信息</span>';
            motdClass = 'offline-motd';
        }

        const onlinePlayersHtml = isOnline
            ? `<span class="stat-value online">${parseInt(data.online_players) || 0}</span>`
            : '<span class="stat-value unknown">?</span>';

        const maxPlayersHtml = isOnline
            ? `<span class="stat-value">${parseMinecraftColors(String(data.max_players))}</span>`
            : (history && history.max_players
                ? `<span class="stat-value unknown">${parseMinecraftColors(String(history.max_players))}</span>`
                : '<span class="stat-value unknown">?</span>');

        const pingDisplayHtml = getPingDisplayHtml(parseInt(data.ping));

        const versionHtml = isOnline
            ? `<span class="stat-value" style="font-size:16px">${parseMOTD(data.version_name) || '未知'}</span>`
            : (history && history.version_name
                ? `<span class="stat-value unknown" style="font-size:16px">${parseMOTD(history.version_name)}</span>`
                : '<span class="stat-value unknown" style="font-size:16px">?</span>');

        const displayAddress = getDisplayAddress(server.host, server.port);

        const playerTagsHtml = data.player_sample && Array.isArray(data.player_sample) && data.player_sample.length > 0
            ? data.player_sample.map(p => {
                const coloredName = parseMinecraftColors(p.name || '');
                return `<span class="player-tag"><span class="player-name">${coloredName}</span></span>`;
            }).join('')
            : '';

        detailCard.innerHTML = `
            ${faviconHtml}
            <h2>${escapeHtml(server.customName || server.host)}</h2>
            <div class="motd ${motdClass}">${motdHtml}</div>
            <div class="stats-grid">
                <div class="stat-item">
                    <div class="stat-label">在线玩家 <span class="help-icon" title="目前服务器在线的玩家">?</span></div>
                    ${onlinePlayersHtml}
                </div>
                <div class="stat-item">
                    <div class="stat-label">最大玩家 <span class="help-icon" title="服务器宣称能容纳的最大玩家数量(可被更改)">?</span></div>
                    ${maxPlayersHtml}
                </div>
                <div class="stat-item">
                    <div class="stat-label">延迟 <span class="help-icon" title="从探针到目标服务器的延时">?</span></div>
                    ${pingDisplayHtml}
                </div>
                <div class="stat-item">
                    <div class="stat-label">版本 <span class="help-icon" title="探测出的服务器主版本(经常显示代理桥的版本)">?</span></div>
                    ${versionHtml}
                </div>
            </div>
            ${isOnline && data.player_sample && data.player_sample.length > 0 ? `
                <div class="player-list">
                    <h3>在线玩家样本 (${data.player_sample.length})</h3>
                    <div class="player-tags">${playerTagsHtml}</div>
                </div>` : ''}
            <div class="server-address-area">
                <div class="server-address-label">服务器地址</div>
                <div class="server-address-copy"
                     onclick="event.stopPropagation(); copyToClipboard('${escapeHtml(displayAddress)}'); this.classList.add('copied'); setTimeout(() => this.classList.remove('copied'), 1500);"
                     title="点击复制地址">
                    <span>${escapeHtml(displayAddress)}</span>
                    <span class="copy-icon">&#x2398;</span>
                </div>
            </div>`;
    } finally {
        isLoadingDetail = false;
    }
}

// ==================== 事件处理 ====================
function selectServer(id) {
    activeServerId = id;
    renderServerList();
    renderMainContent();
    if (window.innerWidth <= 768) {
        sidebar.classList.add('collapsed');
        updateToggleButton();
    }
}

async function handleSave() {
    const name = inputName.value.trim();
    const hostPort = inputHost.value.trim();
    if (!hostPort) { errorMsg.textContent = '请输入服务器地址'; errorMsg.style.display = 'block'; return; }
    const parsed = parseHostPort(hostPort);
    if (!parsed || !parsed.host) { errorMsg.textContent = '请输入有效的服务器地址'; errorMsg.style.display = 'block'; return; }
    const exists = servers.some(s => s.host === parsed.host && s.port === parsed.port);
    if (exists) { errorMsg.textContent = '该服务器已在列表中'; errorMsg.style.display = 'block'; return; }
    const newServer = await addServer(name, hostPort);
    if (newServer) { closeAddModal(); await renderServerList(); selectServer(newServer.id); }
}

function toggleSidebarFn() { sidebar.classList.toggle('collapsed'); updateToggleButton(); }
function updateToggleButton() {
    const isCollapsed = sidebar.classList.contains('collapsed');
    toggleSidebar.innerHTML = isCollapsed ? '&#9654;' : '&#9664;';
    toggleSidebar.title = isCollapsed ? '展开侧边栏' : '折叠侧边栏';
}

// ==================== 后台刷新 ====================
function refreshActiveServer() {
    if (!activeServerId) return;
    const server = servers.find(s => s.id === activeServerId);
    if (!server) return;
    loadServerDetail(server);
}

function startRefresh() {
    if (refreshInterval) clearInterval(refreshInterval);
    refreshInterval = setInterval(refreshActiveServer, 30000);
}

// ==================== 事件监听 ====================
toggleSidebar.addEventListener('click', toggleSidebarFn);
toggleSidebarMain.addEventListener('click', toggleSidebarFn);
btnAdd.addEventListener('click', openAddModal);
btnCancelAdd.addEventListener('click', closeAddModal);
btnSave.addEventListener('click', handleSave);
addModalOverlay.addEventListener('click', (e) => { if (e.target === addModalOverlay) closeAddModal(); });
btnCancelDelete.addEventListener('click', closeDeleteModal);
btnConfirmDelete.addEventListener('click', confirmDelete);
deleteModalOverlay.addEventListener('click', (e) => { if (e.target === deleteModalOverlay) closeDeleteModal(); });
inputHost.addEventListener('keydown', (e) => { if (e.key === 'Enter') handleSave(); });
inputName.addEventListener('keydown', (e) => { if (e.key === 'Enter') inputHost.focus(); });
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { closeAddModal(); closeDeleteModal(); }
    if ((e.ctrlKey || e.metaKey) && e.key === 'b') { e.preventDefault(); toggleSidebarFn(); }
});

// ==================== 初始化 ====================
async function init() {
    await openDB();
    await loadServers();
    await renderServerList();
    renderMainContent();
    startRefresh();
}

// 暴露函数到全局
window.selectServer = selectServer;
window.openDeleteModal = openDeleteModal;
window.copyToClipboard = copyToClipboard;

init();
