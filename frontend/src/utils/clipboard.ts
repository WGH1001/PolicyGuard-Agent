/**
 * HTTP/HTTPS 双兼容剪贴板复制工具：
 * 优先走安全上下文下的 navigator.clipboard.writeText；
 * 在纯 HTTP 内网 IP 部署环境中自动降级为 readonly <textarea> + execCommand('copy')。
 */
export async function copyText(text: string): Promise<boolean> {
  if (!text) return false

  if (
    typeof window !== 'undefined' &&
    window.isSecureContext &&
    typeof navigator !== 'undefined' &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === 'function'
  ) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // 安全上下文接口异常时继续走降级路径
    }
  }

  if (typeof document === 'undefined') return false

  let ta: HTMLTextAreaElement | null = null
  const prevActive = document.activeElement as HTMLElement | null
  try {
    ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.top = '-9999px'
    ta.style.left = '-9999px'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.focus()
    ta.select()
    ta.setSelectionRange(0, text.length)
    const ok = document.execCommand('copy')
    return Boolean(ok)
  } catch {
    return false
  } finally {
    if (ta && ta.parentNode) {
      ta.parentNode.removeChild(ta)
    }
    if (prevActive && typeof prevActive.focus === 'function') {
      try {
        prevActive.focus()
      } catch {
        // 忽略还原焦点异常
      }
    }
  }
}
