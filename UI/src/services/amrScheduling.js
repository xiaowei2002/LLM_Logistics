async function parse(res) {
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(body.detail || `请求失败（${res.status}）`)
  return body
}

export async function optimizeAmrScheduling(payload) {
  return parse(
    await fetch('/api/amr-scheduling/optimize', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  )
}

export async function analyzeAmrResult(result) {
  return parse(
    await fetch('/api/amr-scheduling/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ run_result: result }),
    }),
  )
}

export async function chatAmrScheduling(query, threadId = null) {
  return parse(
    await fetch('/api/amr-scheduling/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, thread_id: threadId }),
    }),
  )
}

export async function fetchAmrCapabilities() {
  return parse(await fetch('/api/amr-scheduling/capabilities'))
}
