/**
 * 零外部依赖安全 Markdown 渲染器（C9.12）：
 * 安全铁律：始终先对原始输入执行完整 HTML 实体转义（& < > " '），
 * 严禁透出任何原始 HTML 标签或 javascript: 链接，防止 XSS 注入。
 */

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function renderInline(escaped: string): string {
  // 先保护行内代码，避免内部 ** 被误解析
  const codeSlots: string[] = []
  let out = escaped.replace(/`([^`\n]+)`/g, (_m, inner: string) => {
    const idx = codeSlots.length
    codeSlots.push(`<code class="md-inline-code">${inner}</code>`)
    return `\u0000CODE${idx}\u0000`
  })

  // 粗体 **...**
  out = out.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>')

  // 安全链接 [label](https://...) 仅放行 http:// 或 https://
  out = out.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>',
  )

  out = out.replace(/\u0000CODE(\d+)\u0000/g, (_m, idxStr: string) => codeSlots[Number(idxStr)] || '')
  return out
}

function splitTableRow(line: string): string[] {
  let s = line.trim()
  if (s.startsWith('|')) s = s.slice(1)
  if (s.endsWith('|')) s = s.slice(0, -1)
  return s.split('|').map((cell) => cell.trim())
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim()
  if (!trimmed.includes('|') || !trimmed.includes('-')) return false
  const cells = splitTableRow(trimmed)
  return cells.length >= 2 && cells.every((c) => /^:?-{3,}:?$/.test(c))
}

export function renderSafeMarkdown(source: string | null | undefined): string {
  if (!source) return ''
  const normalized = source.replace(/\r\n?/g, '\n')
  const lines = normalized.split('\n')
  const blocks: string[] = []
  let i = 0

  while (i < lines.length) {
    const rawLine = lines[i]
    const trimmed = rawLine.trim()

    if (!trimmed) {
      i += 1
      continue
    }

    // 围栏代码块 ```
    if (trimmed.startsWith('```')) {
      const codeLines: string[] = []
      i += 1
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(escapeHtml(lines[i]))
        i += 1
      }
      if (i < lines.length && lines[i].trim().startsWith('```')) {
        i += 1
      }
      blocks.push(`<pre class="md-pre"><code>${codeLines.join('\n')}</code></pre>`)
      continue
    }

    // 标题 # ~ ####
    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/)
    if (headingMatch) {
      const level = headingMatch[1].length
      const content = renderInline(escapeHtml(headingMatch[2].trim()))
      blocks.push(`<h${level} class="md-h md-h${level}">${content}</h${level}>`)
      i += 1
      continue
    }

    // GFM 管道表格
    if (
      trimmed.includes('|') &&
      i + 1 < lines.length &&
      isTableSeparator(lines[i + 1])
    ) {
      const headerCells = splitTableRow(trimmed)
      i += 2
      const bodyRows: string[][] = []
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        bodyRows.push(splitTableRow(lines[i]))
        i += 1
      }
      const thead =
        '<thead><tr>' +
        headerCells.map((c) => `<th>${renderInline(escapeHtml(c))}</th>`).join('') +
        '</tr></thead>'
      const tbody =
        '<tbody>' +
        bodyRows
          .map(
            (row) =>
              '<tr>' +
              headerCells
                .map((_, idx) => `<td>${renderInline(escapeHtml(row[idx] || ''))}</td>`)
                .join('') +
              '</tr>',
          )
          .join('') +
        '</tbody>'
      blocks.push(`<div class="md-table-wrap"><table class="md-table">${thead}${tbody}</table></div>`)
      continue
    }

    // 引用块 >
    if (trimmed.startsWith('>')) {
      const quoteLines: string[] = []
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        const inner = lines[i].trim().replace(/^>\s?/, '')
        quoteLines.push(renderInline(escapeHtml(inner)))
        i += 1
      }
      blocks.push(`<blockquote class="md-quote">${quoteLines.join('<br />')}</blockquote>`)
      continue
    }

    // 无序列表 - / *
    if (/^[-*]\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const itemText = lines[i].replace(/^\s*[-*]\s+/, '').trim()
        items.push(`<li>${renderInline(escapeHtml(itemText))}</li>`)
        i += 1
      }
      blocks.push(`<ul class="md-list md-ul">${items.join('')}</ul>`)
      continue
    }

    // 有序列表 1.
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const itemText = lines[i].replace(/^\s*\d+\.\s+/, '').trim()
        items.push(`<li>${renderInline(escapeHtml(itemText))}</li>`)
        i += 1
      }
      blocks.push(`<ol class="md-list md-ol">${items.join('')}</ol>`)
      continue
    }

    // 普通自然段（合并相邻普通行）
    const paraLines: string[] = []
    while (i < lines.length) {
      const cur = lines[i]
      const curTrim = cur.trim()
      if (
        !curTrim ||
        curTrim.startsWith('```') ||
        /^#{1,4}\s+/.test(curTrim) ||
        curTrim.startsWith('>') ||
        /^\s*[-*]\s+/.test(cur) ||
        /^\s*\d+\.\s+/.test(cur) ||
        (curTrim.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
      ) {
        break
      }
      paraLines.push(renderInline(escapeHtml(cur)))
      i += 1
    }
    if (paraLines.length) {
      blocks.push(`<p class="md-p">${paraLines.join('<br />')}</p>`)
    }
  }

  return blocks.join('')
}
