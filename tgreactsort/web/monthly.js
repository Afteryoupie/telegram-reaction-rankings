'use strict';
const $ = id => document.getElementById(id);
const chat = $('chat'), year = $('year'), month = $('month'), period = $('period'), emoji = $('emoji');
const common = [['', '全部反應'], ['❤', '❤️ 愛心'], ['👍', '👍 讚'], ['👎', '👎 倒讚'], ['🤣', '🤣 笑翻'], ['😂', '😂 大笑'], ['🔥', '🔥 火焰'], ['😍', '😍 愛慕'], ['🥰', '🥰 喜愛']];
const params = new URLSearchParams(location.search);
const now = new Date();
const thisMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
const from = params.get('from');
const initialMonth = params.get('month') || (from && from.slice(0, 7)) || thisMonth;
const validInitial = /^\d{4}-(0[1-9]|1[0-2])$/.test(initialMonth) && initialMonth <= thisMonth && initialMonth >= '2013-01' ? initialMonth : thisMonth;
period.value = ['1', '6', '12', '24', '36', '0'].includes(params.get('months')) ? params.get('months') : '1';
let chosen = (params.get('emoji') || '').replace(/[\ufe0e\ufe0f]/g, '');
let data = null;
let activeJob = null;
let revision = 0;
let pageRevision = 0;
let page = 0;
let matches = 0;
const PAGE_SIZE = 20;
let chats = [];

function option(value, text) { return new Option(text, value); }
function emojiDisplay(value) {
    if (!value) return '';
    return value
        .replace(/\ufe0e/g, '')
        .replace(
            /(\p{Extended_Pictographic})(?![\ufe0f\u{1f3fb}-\u{1f3ff}])/gu,
            ch => /\p{Emoji_Presentation}/u.test(ch) ? ch : `${ch}\ufe0f`
        )
        .replace(/([0-9#*])\u20e3/g, '$1\ufe0f\u20e3');
}
function fillMonths(selected) {
    const selectedYear = Number(year.value);
    const lastMonth = selectedYear === now.getFullYear() ? now.getMonth() + 1 : 12;
    const choices = Array.from({length: lastMonth}, (_, index) => {
        const number = lastMonth - index;
        return option(`${selectedYear}-${String(number).padStart(2, '0')}`, `${number} 月`);
    });
    month.replaceChildren(...choices);
    const previousNumber = Number(selected?.slice(-2)) || lastMonth;
    month.value = `${selectedYear}-${String(Math.min(previousNumber, lastMonth)).padStart(2, '0')}`;
}
year.replaceChildren(...Array.from({length: now.getFullYear() - 2013 + 1}, (_, index) => {
    const value = String(now.getFullYear() - index);
    return option(value, `${value} 年`);
}));
year.value = validInitial.slice(0,4);
fillMonths(validInitial);
function fillEmojis(values = []) {
    const options = new Map(common);
    for (const value of values) if (!options.has(value)) options.set(value, emojiDisplay(value));
    if (chosen && !options.has(chosen)) options.set(chosen, emojiDisplay(chosen));
    emoji.replaceChildren(...[...options].map(([value, text]) => option(value, text)));
    emoji.value = chosen;
}
fillEmojis();
function setStatus(text, kind = '') {
    $('status').textContent = text;
    $('status').className = `status ${kind}`;
    $('cancel').hidden = kind !== 'loading';
}
function connection(text, kind = '') {
    $('connection').textContent = text;
    $('connection').className = `connection ${kind}`;
}
async function request(path, options) {
    const response = await fetch(path, options);
    const payload = await response.json();
    if (!response.ok) { const error = new Error(payload.error || '無法完成查詢。'); error.auth = payload.auth; throw error; }
    return payload;
}
function currentSelection() {
    return chat.value || params.get('chat') || '';
}
function updateURL() {
    const query = new URLSearchParams();
    if (chat.value) query.set('chat', chat.value);
    if (month.value) query.set('month', month.value);
    if (period.value !== '1') query.set('months', period.value);
    if (chosen) query.set('emoji', chosen);
    history.replaceState(null, '', `/?${query}`);
}
async function loadChats() {
    const previous = currentSelection();
    $('reloadChats').disabled = true;
    connection('連線中…');
    try {
        chats = await request('/api/chats');
        const groups = document.createElement('optgroup'); groups.label = '群組';
        const channels = document.createElement('optgroup'); channels.label = '頻道';
        const sorted = [...chats].sort((a, b) => a.title.localeCompare(b.title, 'zh-Hant'));
        for (const info of sorted) (info.kind === 'group' ? groups : channels).append(option(info.id, info.title));
        chat.replaceChildren(option('', '請選擇群組或頻道'), groups, channels);
        chat.disabled = false;
        $('chatCount').textContent = `${groups.children.length} 個群組 · ${channels.children.length} 個頻道`;
        connection('Telegram 已連線', 'connected');
        $('authPanel').hidden = true;
        if (chats.some(item => item.id === previous)) {
            chat.value = previous;
            if (!data || data.chat.id !== previous) startRanking();
        } else {
            // The old viewer used numeric IDs in the file parameter for private chats.
            const legacy = (params.get('file') || '').split('/').pop().replace(/\.csv$/, '');
            if (chats.some(item => item.id === legacy)) {
                chat.value = legacy;
                startRanking();
            } else {
                setStatus('請先選擇群組或頻道。');
            }
        }
    } catch (error) {
        if (error.auth) showAuth(error.auth);
        else { connection('連線失敗', 'error'); setStatus(error.message, 'error'); }
    } finally {
        $('reloadChats').disabled = false;
    }
}
let authStage = '';
function showAuth(stage) {
    authStage = stage;
    $('authPanel').hidden = false;
    $('authError').textContent = '';
    connection('需要登入', 'error');
    const prompt = $('authPrompt');
    prompt.textContent = stage === 'credentials' ? '請輸入 Telegram API 憑證。可在官方網站申請。' : stage === 'phone' ? '請輸入你的 Telegram 手機號碼（含國碼）。' : stage === 'code' ? '請輸入 Telegram App 收到的登入驗證碼。' : '請輸入你的兩步驟驗證密碼。';
    if (stage === 'credentials') {
        const link = element('a', '', '申請 API 憑證 ↗'); link.href = 'https://my.telegram.org/apps'; link.target = '_blank'; link.rel = 'noopener noreferrer'; prompt.append(' ', link);
    }
    const fields = stage === 'credentials' ? [['api_id', 'API ID', 'text'], ['api_hash', 'API Hash', 'password']] : stage === 'phone' ? [['phone', '手機號碼', 'tel']] : stage === 'code' ? [['code', '驗證碼', 'password']] : [['password', '兩步驟驗證密碼', 'password']];
    $('authFields').replaceChildren(...fields.map(([name, title, type]) => { const label = element('label', '', title); const input = element('input'); input.name = name; input.type = type; input.required = true; input.autocomplete = 'off'; input.placeholder = name === 'phone' ? '+886…' : ''; label.append(input); return label; }));
    setStatus('完成登入後即可使用排行榜。');
}
$('authForm').addEventListener('submit', async event => {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(event.target)); body.step = authStage;
    $('authSubmit').disabled = true;
    try {
        const reply = await request('/api/auth', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
        if (reply.stage === 'done') { $('authPanel').hidden = true; await loadChats(); }
        else showAuth(reply.stage);
    } catch (error) { $('authError').textContent = error.message; }
    finally { $('authSubmit').disabled = false; }
});
function resetResult() {
    data = null; page = 0; matches = 0; ++pageRevision;
    $('stats').hidden = true;
    $('ranking').hidden = true;
    $('ranking').replaceChildren();
    $('empty').hidden = false;
    $('empty').querySelector('p').textContent = '正在取得訊息…';
    $('pagination').hidden = true;
    $('export').disabled = true;
    $('rankingTitle').textContent = '訊息排行榜';
    $('resultCaption').textContent = '正在連線 Telegram 並計算表情反應。';
}
function cancel(id) {
    if (id) request(`/api/cancel/${id}`, {method: 'POST'}).catch(() => {});
}
async function startRanking() {
    const ticket = ++revision;
    cancel(activeJob); activeJob = null;
    if (!chat.value || !month.value || !month.validity.valid) {
        resetResult();
        $('refresh').disabled = true;
        $('empty').querySelector('p').textContent = '尚未查詢';
        $('resultCaption').textContent = '選擇聊天室後，即可自動擷取並排序。';
        updateURL();
        setStatus('請選擇聊天室和有效月份。');
        return;
    }
    updateURL(); resetResult();
    const chatId = chat.value, selectedMonth = month.value, selectedPeriod = Number(period.value);
    $('refresh').disabled = false;
    setStatus('正在讀取本機快取並同步 Telegram…', 'loading');
    try {
        const job = await request('/api/rankings', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({chat_id: chatId, month: selectedMonth, months: selectedPeriod})});
        if (ticket !== revision) { cancel(job.id); return; }
        activeJob = job.id;
        while (ticket === revision) {
            const result = await request(`/api/jobs/${job.id}`);
            if (ticket !== revision) return;
            if (result.live_result && result.status !== 'done' && (!data?.live || data.version !== result.live_result.version)) {
                const previous = data;
                data = {...result.live_result, jobId: job.id};
                if (JSON.stringify(previous?.emojis) !== JSON.stringify(data.emojis)) fillEmojis(data.emojis);
                const rendered = await renderRanking(page, Boolean(previous));
                if (ticket !== revision) return;
                if (!rendered) data.version = -1;
                $('stats').hidden = false;
            }
            if (result.status === 'done') {
                activeJob = null; const previous = data; data = {...result.result, jobId: job.id};
                if (JSON.stringify(previous?.emojis) !== JSON.stringify(data.emojis)) fillEmojis(data.emojis);
                await renderRanking(page, Boolean(previous));
                if (ticket !== revision) return;
                $('stats').hidden = false;
                setStatus(`已更新 · ${data.scanned.toLocaleString()} 則訊息 · ${data.cache_count.toLocaleString()} 則來自快取，新增 ${data.new.toLocaleString()} 則，檢查 ${data.checked.toLocaleString()} 則反應，變更 ${data.changed.toLocaleString()} 則`);
                break;
            }
            if (result.status === 'error' || result.status === 'cancelled') throw new Error(result.error || '查詢已取消。');
            const progress = `本機快取 ${result.cache_count.toLocaleString()} 則，新增擷取 ${result.new.toLocaleString()} 則，已檢查 ${result.checked.toLocaleString()} 則反應`;
            const cachedPrefix = data?.live ? '即時排行榜 · ' : data?.cached ? '目前顯示快取結果 · ' : '';
            if (result.status === 'waiting') {
                const remaining = Math.max(0, Math.ceil(result.resume_at - Date.now() / 1000));
                const countdown = remaining >= 60 ? `${Math.floor(remaining / 60)} 分 ${remaining % 60} 秒` : `${remaining} 秒`;
                setStatus(`${cachedPrefix}Telegram 限流${result.flood_streak > 1 ? `（第 ${result.flood_streak} 次）` : ''}，${countdown}後自動繼續。${progress}。`, 'loading');
            } else {
                setStatus(result.status === 'queued' ? '正在等待 Telegram 連線…' : result.status === 'reading_cache' ? '正在讀取本機快取…' : result.status === 'finalizing' ? `${cachedPrefix}正在整理排行榜…${progress}。` : `${cachedPrefix}${progress}…`, 'loading');
            }
            await new Promise(resolve => setTimeout(resolve, 500));
        }
    } catch (error) {
        if (ticket !== revision) return;
        activeJob = null;
        if (error.auth) showAuth(error.auth);
        else if (data?.live || data?.cached) {
            data.stopped = true;
            await renderRanking(page, true);
            if (ticket !== revision) return;
            setStatus(`同步未完成，保留目前部分排行榜。${error.message}`, 'warning');
        }
        else {
            setStatus(error.message, 'error');
            $('empty').querySelector('p').textContent = '查詢未完成，可按「更新資料」再試一次。';
            $('resultCaption').textContent = '請重試查詢。';
        }
    }
}
const countFor = row => chosen ? (row.reactions[chosen] || 0) : row.total;
async function renderRanking(targetPage = 0, keepCurrent = false) {
    if (!data) return;
    const ticket = ++pageRevision;
    const jobId = data.jobId;
    const reaction = chosen;
    if (!keepCurrent) {
        $('export').disabled = true;
        $('previous').disabled = true;
        $('next').disabled = true;
        $('ranking').hidden = true;
        $('ranking').replaceChildren();
        $('empty').hidden = false;
        $('empty').querySelector('p').textContent = '正在載入排行榜…';
    }
    const label = emoji.selectedOptions[0]?.textContent || emojiDisplay(chosen) || '全部反應';
    $('rankingTitle').textContent = `${data.chat.title} · ${label}排行榜`;
    const start = (data.start_month || data.month).replace('-', ' 年 ') + ' 月';
    const end = data.month.replace('-', ' 年 ') + ' 月';
    $('resultCaption').textContent = `${start === end ? end : `${start} ～ ${end}`} · ${data.chat.kind === 'group' ? '群組' : '頻道'}${data.live ? (data.stopped ? ' · 已暫停的部分結果' : ' · 即時結果（擷取中）') : data.cached ? ` · 本機快取（${new Date(data.fetched_at).toLocaleString('zh-TW', {dateStyle: 'short', timeStyle: 'short'})}）` : ''}`;
    $('scanned').textContent = data.scanned.toLocaleString();
    $('reacted').textContent = data.reacted.toLocaleString();
    try {
        const params = new URLSearchParams({emoji: reaction, offset: String(targetPage * PAGE_SIZE), cached: data.cached ? '1' : '0', live: data.live ? '1' : '0'});
        const result = await request(`/api/jobs/${jobId}/page?${params}`);
        if (ticket !== pageRevision || data?.jobId !== jobId) return false;
        if (result.matches && targetPage * PAGE_SIZE >= result.matches) return renderRanking(Math.floor((result.matches - 1) / PAGE_SIZE), true);
        const moved = page !== targetPage;
        page = targetPage;
        matches = result.matches;
        $('matches').textContent = matches.toLocaleString();
        $('highest').textContent = result.highest.toLocaleString();
        $('export').disabled = !matches;
        $('empty').hidden = result.messages.length > 0;
        $('empty').querySelector('p').textContent = data.live && !data.stopped ? '正在擷取或更新，符合條件的訊息會即時出現。' : data.scanned ? '已讀取範圍內沒有符合所選表情的訊息。' : '這個時間範圍沒有可讀取的訊息。';
        $('ranking').hidden = !result.messages.length;
        $('ranking').replaceChildren(...result.messages.map((row, index) => rowElement(row, page * PAGE_SIZE + index)));
        $('pagination').hidden = matches <= PAGE_SIZE;
        $('previous').disabled = page === 0;
        $('next').disabled = (page + 1) * PAGE_SIZE >= matches;
        $('pageInfo').textContent = `${(page * PAGE_SIZE + 1).toLocaleString()}–${Math.min((page + 1) * PAGE_SIZE, matches).toLocaleString()} / ${matches.toLocaleString()} 則`;
        if (moved) document.querySelector('.results').scrollIntoView({block: 'start'});
        return true;
    } catch (error) {
        if (ticket !== pageRevision || data?.jobId !== jobId) return false;
        if (!keepCurrent || $('ranking').hidden) $('empty').querySelector('p').textContent = error.message;
        return false;
    }
}
function element(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
}
function rowElement(row, index) {
    const li = element('li'); li.dataset.messageId = row.id;
    const rank = element('span', 'rank', index + 1);
    const body = element('div', 'message-body');
    body.append(element('div', 'message-date', new Date(row.date).toLocaleString('zh-TW', {dateStyle: 'medium', timeStyle: 'short'})));
    body.append(element('div', `message-text${row.text ? '' : ' media'}`, row.text || '媒體訊息／無文字'));
    const reactions = element('div', 'reactions');
    const entries = Object.entries(row.reactions).sort(([a, ac], [b, bc]) => (b === chosen) - (a === chosen) || bc - ac);
    for (const [reaction, n] of entries) reactions.append(element('span', `reaction${reaction === chosen ? ' selected' : ''}`, `${emojiDisplay(reaction)} ${n.toLocaleString()}`));
    body.append(reactions);
    const score = element('div', 'score');
    score.append(element('div', 'score-number', countFor(row).toLocaleString()), element('div', 'score-label', chosen ? `${emojiDisplay(chosen)} 反應` : '總反應'));
    const link = element('a', '', '開啟訊息 ↗'); link.href = row.link; link.target = '_blank'; link.rel = 'noopener noreferrer'; score.append(link);
    li.append(rank, body, score);
    return li;
}
$('export').addEventListener('click', () => {
    if (!data || !matches) return;
    const params = new URLSearchParams({emoji: chosen, cached: data.cached ? '1' : '0', live: data.live ? '1' : '0'});
    const link = element('a');
    link.href = `/api/jobs/${data.jobId}/csv?${params}`;
    link.download = `${data.chat.title}-${data.start_month !== data.month ? `${data.start_month}至${data.month}` : data.month}-${chosen || '全部反應'}${data.cached ? '-快取' : data.live ? '-部分結果' : ''}.csv`;
    document.body.append(link);
    link.click();
    link.remove();
});
chat.addEventListener('change', () => { chosen = emoji.value; startRanking(); });
year.addEventListener('change', () => { fillMonths(month.value); startRanking(); });
month.addEventListener('change', startRanking);
period.addEventListener('change', startRanking);
$('cancel').addEventListener('click', () => {
    ++revision;
    cancel(activeJob); activeJob = null;
    if (data?.live || data?.cached) {
        data.stopped = true;
        renderRanking(page, true);
        setStatus('已停止擷取，保留目前已取得的部分排行榜。');
        return;
    }
    resetResult();
    $('empty').querySelector('p').textContent = '查詢已取消';
    $('resultCaption').textContent = '可調整時間範圍後更新資料。';
    setStatus('已取消擷取。');
});
emoji.addEventListener('change', () => { chosen = emoji.value; updateURL(); renderRanking(0); });
$('refresh').addEventListener('click', startRanking);
$('reloadChats').addEventListener('click', loadChats);
$('previous').addEventListener('click', () => { if (page > 0) renderRanking(page - 1); });
$('next').addEventListener('click', () => { if ((page + 1) * PAGE_SIZE < matches) renderRanking(page + 1); });
loadChats();
