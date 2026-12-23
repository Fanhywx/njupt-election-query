class BalanceError extends Error {}

function endpointFrom(value) {
  let url;
  try { url = new URL(String(value || '').trim()); } catch {
    throw new BalanceError('请先配置完整的 HTTPS 余电查询地址');
  }
  if (url.protocol !== 'https:' || url.username || url.password || url.hash) {
    throw new BalanceError('余电查询地址须使用 HTTPS，且不能含用户名、密码或片段');
  }
  return url;
}

function settingText(ctx, key) {
  const value = ctx.config.get(key);
  return typeof value === 'string' ? value.trim() : '';
}

function deadline(signals, timeoutMs) {
  const controller = new AbortController();
  const cleanup = [];
  for (const signal of signals.filter(Boolean)) {
    const cancel = () => controller.abort(new Error('操作已取消'));
    if (signal.aborted) cancel();
    else signal.addEventListener('abort', cancel, { once: true });
    cleanup.push(() => signal.removeEventListener('abort', cancel));
  }
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort(new Error('请求超时'));
  }, timeoutMs);
  return {
    signal: controller.signal,
    get timedOut() { return timedOut; },
    dispose() { clearTimeout(timer); cleanup.forEach((fn) => fn()); },
  };
}

function formatAmount(body) {
  const raw = body?.remainingElectricity;
  let amount = typeof raw === 'string' && /^-?\d+(?:\.\d+)?$/.test(raw.trim()) ? Number(raw) : raw;
  let unit = typeof body?.unit === 'string' ? body.unit.trim() : '';

  // 也接受学校原始 errmsg，例如“当前房间余额为203.17元,订单状态为[未缴费]”。
  if (!Number.isFinite(amount)) {
    const message = [body?.errmsg, body?.message].find((value) => typeof value === 'string');
    const match = typeof message === 'string'
      ? message.match(/当前房间余额为\s*(-?\d+(?:\.\d+)?)\s*(元|度)/)
      : null;
    if (match) {
      amount = Number(match[1]);
      unit = unit || match[2];
    }
  }

  if (!Number.isFinite(amount) || (unit && !['度', 'kWh', '元'].includes(unit))) {
    throw new BalanceError('接口响应中没有可识别的剩余电费字段；请核对接口返回格式和单位');
  }
  return { amount, unit: unit === 'kWh' ? '度' : unit };
}

function formatTimestamp(value) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric) || numeric <= 0) return '未知';
  const date = new Date(numeric > 1e12 ? numeric : numeric * 1000);
  if (!Number.isFinite(date.getTime())) return '未知';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit',
      hour12: false,
    }).format(date).replaceAll('/', '-');
  } catch {
    return date.toISOString();
  }
}

function isStale(body) {
  return body?.live === false || body?.stale === true || body?.sessionExpired === true;
}

function formatBalance(body) {
  const lines = [];
  if (isStale(body)) lines.push('目前读不到数据，以下为缓存数据：');
  if (Array.isArray(body?.rooms) && body.rooms.length) {
    const items = body.rooms.map((room) => ({
      label: room?.label || room?.room || '宿舍',
      ...formatAmount(room),
    }));
    const units = new Set(items.map((item) => item.unit).filter(Boolean));
    const header = units.size === 1 && units.has('元')
      ? '宿舍剩余电费：'
      : units.size === 1 && units.has('度')
        ? '宿舍剩余电量：'
        : '宿舍剩余：';
    lines.push(header);
    lines.push(items.map((item) => `${item.label}：${item.amount} ${item.unit || '度'}`).join('\n'));
  } else {
    const one = formatAmount(body);
    lines.push(one.unit === '元' ? `宿舍剩余电费：${one.amount} 元` : `宿舍剩余电量：${one.amount} 度`);
  }
  lines.push(`刷新时间：${formatTimestamp(body?.checkedAt)}`);
  lines.push(`读取时间：${formatTimestamp(body?.readAt ?? Math.floor(Date.now() / 1000))}`);
  return lines.join('\n');
}

function roomSettings(ctx) {
  return {
    campus: settingText(ctx, 'campus'),
    building: settingText(ctx, 'building'),
    floor: settingText(ctx, 'floor'),
    room: settingText(ctx, 'room'),
  };
}

export default {
  setup(ctx) {
    const requestBalance = async (execution) => {
      const endpoint = endpointFrom(ctx.config.get('endpoint'));
      const token = ctx.config.get('token') || '';
      const timeoutMs = ctx.config.get('timeoutMs') ?? 15000;
      if (typeof token !== 'string' || /[\r\n]/.test(token)) throw new BalanceError('接口令牌配置无效');
      if (!Number.isSafeInteger(timeoutMs) || timeoutMs < 1000 || timeoutMs > 20000) {
        throw new BalanceError('请求超时须为 1000 到 20000 的整数毫秒');
      }
      const room = roomSettings(ctx);
      const requestBody = Object.fromEntries(Object.entries(room).filter(([, value]) => value));
      const requestText = JSON.stringify(requestBody);
      const operation = deadline([execution?.signal, ctx.lifecycle.signal], timeoutMs);
      try {
        // The private FRP endpoint is HTTP-only; its token only allows reading
        // one dorm balance and never exposes the school session cookie.  All
        // other endpoints must be HTTPS.
        const headers = {
          accept: 'application/json',
          'content-type': 'application/json',
          ...(token ? { authorization: `Bearer ${token}` } : {}),
        };
        const response = await ctx.http.fetch(endpoint.href, {
          method: 'POST', redirect: 'manual', headers, body: requestText,
          signal: operation.signal, timeoutMs, maxBytes: 256 * 1024,
        });
        if (operation.signal.aborted) throw new BalanceError('操作已取消');
        if (!response.ok) {
          let detail = '';
          try {
            const errorBody = await response.json();
            if (typeof errorBody?.error === 'string') detail = errorBody.error.trim().slice(0, 160);
          } catch { /* non-JSON error body */ }
          throw new BalanceError(`目前读不到数据：${detail || `余电服务返回 HTTP ${response.status}，请检查接口地址、令牌和服务状态`}`);
        }
        if (response.truncated) throw new BalanceError('目前读不到数据：余电响应超过 256 KiB 上限');
        let body;
        try { body = await response.json(); } catch { throw new BalanceError('目前读不到数据：余电服务未返回有效 JSON'); }
        if (operation.signal.aborted) throw new BalanceError('操作已取消');
        return body;
      } catch (error) {
        if (execution?.signal?.aborted || ctx.lifecycle.signal.aborted) throw new BalanceError('操作已取消');
        if (operation.timedOut) throw new BalanceError('目前读不到数据：余电查询请求超时，请稍后手动重试');
        if (error instanceof BalanceError) throw error;
        throw new BalanceError('目前读不到数据：余电查询请求失败，请检查网络和服务配置');
      } finally {
        operation.dispose();
      }
    };

    const queryBalance = async (execution) => {
      const body = await requestBalance(execution);
      try {
        return formatBalance(body);
      } catch (error) {
        if (error instanceof BalanceError && !error.message.startsWith('目前读不到数据')) {
          throw new BalanceError(`目前读不到数据：${error.message}`);
        }
        throw error;
      }
    };

    const allowed = (chatKey) => {
      const groupId = settingText(ctx, 'groupId');
      return /^[1-9]\d{0,14}$/.test(groupId) && chatKey === `group:${groupId}`;
    };
    const groupQuery = async (execution) => {
      if (!allowed(execution?.chatKey)) throw new BalanceError('此会话未启用余电查询');
      const result = await queryBalance(execution);
      if (!allowed(execution.chatKey)) throw new BalanceError('此会话未启用余电查询');
      return result;
    };

    let alertTimer;
    let firstAlertTimer;
    let alertBusy = false;
    const alertThreshold = () => {
      const numeric = Number(ctx.config.get('alertThreshold'));
      return Number.isFinite(numeric) && numeric > 0 ? numeric : 15;
    };
    const alertState = () => {
      const value = ctx.storage.get('lowBalanceAlertState');
      return value && typeof value === 'object' && !Array.isArray(value) ? { ...value } : {};
    };
    const checkLowBalance = async () => {
      if (alertBusy || ctx.lifecycle.signal.aborted) return;
      const groupId = settingText(ctx, 'groupId');
      if (!/^[1-9]\d{0,14}$/.test(groupId)) return;
      alertBusy = true;
      try {
        const body = await requestBalance({ signal: ctx.lifecycle.signal });
        const rooms = Array.isArray(body?.rooms) ? body.rooms : [body];
        const threshold = alertThreshold();
        const previous = alertState();
        const next = { ...previous };
        const newly = [];
        for (const room of rooms) {
          let item;
          try { item = formatAmount(room); } catch { continue; }
          if (item.unit !== '元') continue;
          const id = String(room?.id || room?.room || room?.label || 'room');
          const was = previous[id] === true;
          const below = item.amount < threshold;
          if (below && !was) {
            newly.push({ label: room?.label || room?.room || '宿舍', amount: item.amount });
          }
          if (below) next[id] = true;
          else delete next[id];
        }
        if (newly.length) {
          const lines = [];
          if (isStale(body)) lines.push('目前读不到数据，以下为缓存数据：');
          lines.push(`宿舍电费低于 ${threshold} 元：`);
          for (const item of newly) lines.push(`${item.label}：${item.amount} 元`);
          lines.push(`刷新时间：${formatTimestamp(body?.checkedAt)}`);
          lines.push(`读取时间：${formatTimestamp(body?.readAt ?? Math.floor(Date.now() / 1000))}`);
          const receipt = await ctx.send(`group:${groupId}`, [{ type: 'text', text: lines.join('\n') }], { signal: ctx.lifecycle.signal });
          if (!receipt || receipt.ok !== true) {
            ctx.log.warn?.('低余额告警发送未确认，暂不记录告警状态');
            return;
          }
        }
        if (JSON.stringify(next) !== JSON.stringify(previous)) {
          ctx.storage.set('lowBalanceAlertState', next);
        }
      } catch (error) {
        if (!ctx.lifecycle.signal.aborted) {
          ctx.log.warn?.(`低余额告警检查失败：${error?.message || error}`);
        }
      } finally {
        alertBusy = false;
      }
    };
    const rescheduleAlert = () => {
      alertTimer?.stop();
      firstAlertTimer?.stop();
      const groupId = settingText(ctx, 'groupId');
      if (!/^[1-9]\d{0,14}$/.test(groupId)) return;
      alertTimer = ctx.scheduler.every(5 * 60 * 1000, checkLowBalance, { name: 'low-balance-alert' });
      firstAlertTimer = ctx.scheduler.at(new Date(Date.now() + 3000), checkLowBalance, { name: 'low-balance-alert-first' });
    };
    rescheduleAlert();
    ctx.config.onChange(rescheduleAlert);
    ctx.lifecycle.onStop(() => {
      alertTimer?.stop();
      firstAlertTimer?.stop();
    });

    ctx.registerTool({
      id: 'query', name: '查询宿舍余电', category: 'utility', scopes: ['net.outbound'],
      description: '只在指定 QQ 群查询管理员预设宿舍的剩余电费或电量，不接受房号参数，不收款或充值。',
      params: { type: 'object', additionalProperties: false, properties: {} },
      async handler(_args, execution) { return groupQuery(execution); },
    });

    ctx.registerCommand('/电费', async ({ args, signal, chatKey }) => {
      if (!allowed(chatKey)) return '此会话未启用余电查询';
      if (args?.trim()) return '请只发送 /电费，无需填写房号或其他信息。';
      try { return await groupQuery({ signal, chatKey }); }
      catch (error) {
        if (!allowed(chatKey)) return '此会话未启用余电查询';
        if (error instanceof BalanceError && error.message) return error.message;
        return '目前读不到数据：暂时查不到余电，请稍后重试或联系管理员。';
      }
    });
    ctx.log.info('南邮宿舍余电查询工具已注册（只读，支持指定群聊 /电费、时间戳和低余额告警）');
  },
};
