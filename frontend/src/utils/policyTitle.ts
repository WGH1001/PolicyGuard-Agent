/**
 * C9.18 · 政策标题末尾脏后缀清洗工具（纯展示层清洗，不改动历史数据库原文）。
 * 仅剥离字符串结尾冗余栏目后缀（如 `_政策文件`、`_政策解读`、`政策解读_政策解读`、` - 政策文件`、`__通知公告`），
 * 避免误伤正常标题中的业务词汇；若剥离后为空则回退原始标题。
 */

const DUP_SUFFIX_RE =
  /(?:政策解读|政策文件|通知公告|政策动态)[_\-\u2014\u2013\s]+(?:政策解读|政策文件|通知公告|政策动态)\s*$/
const SEP_SUFFIX_RE =
  /(?:\s*[_\-\u2014\u2013|/·•]+\s*)(?:政策文件|政策解读|通知公告|政策动态|政务公开|信息公开|最新政策|政策原文)\s*$/
const TRAILING_SEP_RE = /[_\-\u2014\u2013|]+$/

export function cleanPolicyTitle(title?: string | null): string {
  const raw = (title ?? '').trim()
  if (!raw) return ''
  let cur = raw
  for (let i = 0; i < 6; i += 1) {
    let nxt = cur.replace(DUP_SUFFIX_RE, '').trim()
    nxt = nxt.replace(SEP_SUFFIX_RE, '').trim()
    nxt = nxt.replace(TRAILING_SEP_RE, '').trim()
    if (nxt === cur) break
    cur = nxt
  }
  return cur || raw
}
