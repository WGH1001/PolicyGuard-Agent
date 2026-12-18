const AUTH_STORAGE_KEY = 'policyguard_auth'

export interface SseErrorInfo {
  status?: number
  code?: string
  message: string
}

export interface PostSseHandlers {
  onEvent: (eventName: string, data: unknown) => void
  onError?: (err: SseErrorInfo) => void
  onClose?: () => void
  signal?: AbortSignal
}

function getStoredToken(): string | null {
  try {
    const raw = localStorage.getItem(AUTH_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as { token?: string }
    return typeof parsed.token === 'string' && parsed.token.trim() ? parsed.token.trim() : null
  } catch {
    return null
  }
}

function parseErrorBody(status: number, text: string): SseErrorInfo {
  try {
    const parsed = JSON.parse(text) as { detail?: unknown }
    const detail = parsed?.detail
    if (detail && typeof detail === 'object') {
      const obj = detail as { code?: unknown; message?: unknown }
      return {
        status,
        code: typeof obj.code === 'string' ? obj.code : undefined,
        message: typeof obj.message === 'string' && obj.message.trim()
          ? obj.message.trim()
          : `请求失败（HTTP ${status}）`,
      }
    }
    if (typeof detail === 'string' && detail.trim()) {
      return { status, message: detail.trim() }
    }
  } catch {
    // 忽略非 JSON 错误体
  }
  return { status, message: `请求失败（HTTP ${status}）` }
}

/**
 * 基于 fetch + ReadableStream + AbortController 的通用 POST SSE 客户端。
 * - 自动携带 Authorization: Bearer <token>
 * - 兼容 \r\n\r\n 与 \n\n 事件分隔及多行 data: 拼接
 * - 401 时与 http.ts 对齐清理本地会话并跳转 /login
 * - 返回手动中止函数 () => void
 */
export function postSseStream(
  url: string,
  body: unknown,
  handlers: PostSseHandlers,
): () => void {
  const controller = new AbortController()
  let stopped = false

  const forwardAbort = () => {
    stopped = true
    controller.abort()
  }
  if (handlers.signal) {
    if (handlers.signal.aborted) {
      forwardAbort()
      return () => {
        stopped = true
      }
    }
    handlers.signal.addEventListener('abort', forwardAbort, { once: true })
  }

  const cleanupListener = () => {
    if (handlers.signal) {
      handlers.signal.removeEventListener('abort', forwardAbort)
    }
  }

  const dispatchBlock = (block: string) => {
    const lines = block.split(/\r?\n/)
    let eventName = 'message'
    const dataLines: string[] = []
    for (const line of lines) {
      if (!line || line.startsWith(':')) continue
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim() || 'message'
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart())
      }
    }
    if (dataLines.length === 0) return
    const rawData = dataLines.join('\n')
    try {
      const parsed: unknown = JSON.parse(rawData)
      handlers.onEvent(eventName, parsed)
    } catch {
      handlers.onEvent(eventName, rawData)
    }
  }

  void (async () => {
    try {
      const token = getStoredToken()
      const response = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'text/event-stream',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify(body),
        signal: controller.signal,
      })

      if (response.status === 401) {
        const errInfo: SseErrorInfo = {
          status: 401,
          code: 'unauthorized',
          message: '登录状态已失效，请重新登录',
        }
        try {
          localStorage.removeItem(AUTH_STORAGE_KEY)
        } catch {
          // 忽略存储清理异常
        }
        if (typeof window !== 'undefined' && window.location.pathname !== '/login') {
          window.location.href = '/login'
        }
        if (!stopped) handlers.onError?.(errInfo)
        return
      }

      if (!response.ok || !response.body) {
        const errText = await response.text().catch(() => '')
        if (!stopped) {
          handlers.onError?.(parseErrorBody(response.status, errText))
        }
        return
      }

      const reader = response.body.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''

      while (!stopped && !controller.signal.aborted) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })

        const parts = buffer.split(/\r?\n\r?\n/)
        buffer = parts.pop() || ''
        for (const block of parts) {
          if (stopped || controller.signal.aborted) break
          if (block.trim()) {
            dispatchBlock(block)
          }
        }
      }

      if (!stopped && !controller.signal.aborted) {
        buffer += decoder.decode()
        if (buffer.trim()) {
          dispatchBlock(buffer)
        }
        handlers.onClose?.()
      }
    } catch (err: unknown) {
      if (stopped || controller.signal.aborted || (err as { name?: string })?.name === 'AbortError') {
        return
      }
      handlers.onError?.({
        message: err instanceof Error ? err.message : '流式连接异常中断，请重试',
      })
    } finally {
      cleanupListener()
    }
  })()

  return () => {
    stopped = true
    controller.abort()
    cleanupListener()
  }
}
