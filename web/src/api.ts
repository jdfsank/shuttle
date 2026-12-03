export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message)
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...init?.headers },
    })
  } catch {
    throw new ApiError('无法连接后端服务，请确认服务已启动后重试。', 0)
  }
  if (!response.ok) {
    let message = `请求失败（${response.status}）`
    try {
      const body = await response.json()
      if (typeof body.detail === 'string') message = body.detail
      else if (Array.isArray(body.detail)) {
        const fields = body.detail
          .filter((item: { msg?: string } | null) => item && typeof item.msg === 'string')
          .map((item: { loc?: (number | string)[]; msg: string }) =>
            [item.loc?.filter(part => part !== 'body').join('.'), item.msg].filter(Boolean).join(' · '),
          )
        if (fields.length) message = fields.join('\n')
      } else if (typeof body.message === 'string') message = body.message
    } catch {
      /* the response body may be plain text */
    }
    throw new ApiError(message, response.status)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export function asMessage(error: unknown) {
  return error instanceof Error ? error.message : '发生了未知错误，请重试。'
}
