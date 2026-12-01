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
      const body = (await response.json()) as {
        detail?: string
        message?: string
      }
      message = body.detail ?? body.message ?? message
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
