import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Circle,
  Clock3,
  Code2,
  ExternalLink,
  FileCode2,
  GitBranch,
  GitCommitHorizontal,
  GitPullRequest,
  LoaderCircle,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Workflow,
  X,
} from 'lucide-react'
import {
  ReactFlow,
  Background,
  Controls,
  Handle,
  Position,
  type Edge,
  type Node,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { ApiError, api, asMessage } from './api'
import type {
  Check as CheckType,
  Finding,
  Graph,
  GraphEdge,
  GraphNode,
  Health,
  Plan,
  Repo,
  Round,
  Task,
  TaskPage,
  VerificationEnvironment,
} from './types'

const PAGE_SIZE = 8
const DEFAULT_REPO = 'https://github.com/jdfsank/shuttle'
const statusLabels: Record<string, string> = {
  aligning_goal: '正在梳理目标',
  awaiting_goal: '确认目标',
  aligning_plan: '正在制定方案',
  awaiting_plan: '确认执行方案',
  running: '执行中',
  ready: '等待发布',
  blocked: '需要处理',
  publishing: '正在创建 PR',
  published: '已创建 PR',
}

function relationshipLabel(kind: string) {
  if (kind === 'shadowed_route') return '已遮蔽的路由声明'
  if (kind.startsWith('shadowed_handles_')) return `${kind.slice('shadowed_handles_'.length)} 处理关系 · 已遮蔽`
  if (kind === 'uses_view_class') return '注册的视图类'
  if (kind === 'handles_ANY') return '函数入口 · HTTP 方法由视图决定'
  const match = /^possible_(handles|defines)_(.+)$/.exec(kind)
  if (!match) return kind
  const target = match[1] === 'handles' ? '处理函数' : '路由声明'
  return `${match[2].toUpperCase()} ${target} · 待运行时确认`
}

function edgeKind(kind: string) {
  return kind.replace(/^possible_/, '')
}

function handlerEdgesFor(edge: GraphEdge, edges: GraphEdge[]) {
  if (edge.reachable === false) return []
  const kind = edgeKind(edge.kind)
  if (kind.startsWith('handles_')) return [edge]

  const requestMethod =
    kind === 'calls_api' ? edge.request_method?.toUpperCase() : undefined
  const method = kind.startsWith('defines_')
    ? kind.slice('defines_'.length).toLowerCase()
    : null
  return edges.filter((candidate) => {
    if (candidate.reachable === false) return false
    const candidateKind = edgeKind(candidate.kind)
    if (!candidateKind.startsWith('handles_') || candidate.source !== edge.target)
      return false
    if (requestMethod) {
      const handlerMethod = candidateKind.slice('handles_'.length).toUpperCase()
      if (handlerMethod !== requestMethod && handlerMethod !== 'ANY') return false
    }
    if (method && candidateKind.slice('handles_'.length).toLowerCase() !== method)
      return false
    return kind === 'calls_api' || !edge.pattern || candidate.pattern === edge.pattern
  })
}

function hasOverlappingRoutePatterns(edge: GraphEdge, edges: GraphEdge[]) {
  const kind = edgeKind(edge.kind)
  const routeId = kind.startsWith('handles_') ? edge.source : edge.target
  const patterns = new Set(
    edges
      .filter(
        (candidate) =>
          edgeKind(candidate.kind).startsWith('handles_') &&
          candidate.source === routeId &&
          !!candidate.pattern,
      )
      .map((candidate) => candidate.pattern),
  )
  return patterns.size > 1
}

function RoutePrecedence({ edge, onOpen }: {
  edge: GraphEdge
  onOpen: (path: string, line: number) => void
}) {
  const winner = edge.shadowed_by
  if (edge.django_order == null && !winner) return null
  return (
    <div className="route-precedence">
      {edge.django_order != null && <small>匹配顺序 {edge.django_order} · {edge.django_group}</small>}
      {winner && (
        <>
          <small>{edge.http_method ? `${edge.http_method} · ` : ''}先匹配 {winner.path}:{winner.line}</small>
          <button type="button" onClick={() => onOpen(winner.path, winner.line)}>查看先匹配的声明</button>
        </>
      )}
    </div>
  )
}

function updateUrl(changes: Record<string, string | null>) {
  const next = new URL(window.location.href)
  Object.entries(changes).forEach(([key, value]) =>
    value ? next.searchParams.set(key, value) : next.searchParams.delete(key),
  )
  window.history.replaceState(
    {},
    '',
    `${next.pathname}${next.search}${next.hash}`,
  )
  window.dispatchEvent(new PopStateEvent('popstate'))
}

function useQuery() {
  const [query, setQuery] = useState(
    () => new URLSearchParams(window.location.search),
  )
  useEffect(() => {
    const refresh = () => setQuery(new URLSearchParams(window.location.search))
    window.addEventListener('popstate', refresh)
    return () => window.removeEventListener('popstate', refresh)
  }, [])
  return query
}

function GraphNodeView({
  data,
}: {
  data: { label: string; kind: string; path: string; active: boolean }
}) {
  return (
    <>
      <Handle type="target" position={Position.Left} />
      <div className={`graph-node ${data.active ? 'is-active' : ''}`}>
        <span className="graph-node-kind">{data.kind}</span>
        <span className="graph-node-label">{data.label}</span>
        <span className="graph-node-path">{data.path}</span>
      </div>
      <Handle type="source" position={Position.Right} />
    </>
  )
}
const nodeTypes = { architecture: GraphNodeView }

function StatusDot({ status }: { status: string }) {
  return <span className={`status-dot status-${status}`} aria-hidden="true" />
}

function CheckMark({ status }: { status: string }) {
  if (status === 'passed')
    return <CheckCircle2 size={16} className="check-passed" />
  if (status === 'failed')
    return <AlertCircle size={16} className="check-failed" />
  if (status === 'blocked')
    return <ShieldCheck size={16} className="check-blocked" />
  return <Circle size={16} className="check-pending" />
}

export default function App() {
  const query = useQuery()
  const [health, setHealth] = useState<Health | null>(null)
  const [healthError, setHealthError] = useState('')
  const [healthBusy, setHealthBusy] = useState(false)
  const [repos, setRepos] = useState<Repo[]>([])
  const [repoError, setRepoError] = useState('')
  const [importError, setImportError] = useState('')
  const importInFlight = useRef(false)
  const repoUrlField = useRef<HTMLInputElement>(null)
  const [repoUrl, setRepoUrl] = useState(DEFAULT_REPO)
  const [branch, setBranch] = useState('')
  const [importBusy, setImportBusy] = useState(false)
  const [selectedRepoId, setSelectedRepoId] = useState(query.get('repo') ?? '')
  const [graph, setGraph] = useState<Graph | null>(null)
  const [graphBusy, setGraphBusy] = useState(false)
  const [graphError, setGraphError] = useState('')
  const [selectedNode, setSelectedNode] = useState<GraphNode | null>(null)
  const [selectedEdge, setSelectedEdge] = useState<Graph['edges'][number] | null>(null)
  const sourceRequestRef = useRef(0)
  const [sourceTarget, setSourceTarget] = useState<{
    label: string
    path: string
    line: number
  } | null>(null)
  const [source, setSource] = useState<{
    path: string
    content: string
    start_line: number
  } | null>(null)
  const [sourceError, setSourceError] = useState('')
  const [sourceBusy, setSourceBusy] = useState(false)
  const [tasks, setTasks] = useState<TaskPage>({
    items: [],
    total: 0,
    page: 1,
    page_size: PAGE_SIZE,
  })
  const [tasksBusy, setTasksBusy] = useState(false)
  const [tasksError, setTasksError] = useState('')
  const [taskRequest, setTaskRequest] = useState('')
  const [taskBusy, setTaskBusy] = useState(false)
  const [actionError, setActionError] = useState('')
  const [activeTask, setActiveTask] = useState<Task | null>(null)
  const [detailBusy, setDetailBusy] = useState(false)
  const [goalDraft, setGoalDraft] = useState('')
  const [acceptanceDraft, setAcceptanceDraft] = useState('')
  const [nonGoalsDraft, setNonGoalsDraft] = useState('')
  const [clarificationDrafts, setClarificationDrafts] = useState<string[]>([])
  const [scopeDraft, setScopeDraft] = useState('')
  const [constraintsDraft, setConstraintsDraft] = useState('')
  const [checksDraft, setChecksDraft] = useState('[]')
  const [reviewTab, setReviewTab] = useState<'evidence' | 'diff'>('evidence')
  const streamRef = useRef<EventSource | null>(null)
  const repoRefreshAttempts = useRef(new Set<string>())

  const page = Math.max(1, Number(query.get('page') ?? 1) || 1)
  const statusFilter = query.get('status') ?? ''
  const selectedTaskId = query.get('task') ?? ''
  const selectedRepo = repos.find((repo) => repo.id === selectedRepoId) ?? null
  const activeTaskRepo = activeTask
    ? repos.find((repo) => repo.id === activeTask.repo_id) ?? null
    : null
  const goalConfirmed = activeTask
    ? !['aligning_goal', 'awaiting_goal'].includes(activeTask.status) &&
      (activeTask.status !== 'blocked' ||
        activeTask.approvals?.some((approval) => approval.kind === 'goal') ===
          true)
    : false

  const loadHealth = useCallback(async () => {
    setHealthBusy(true)
    try {
      setHealth(await api<Health>('/health'))
      setHealthError('')
    } catch (error) {
      setHealthError(asMessage(error))
    } finally {
      setHealthBusy(false)
    }
  }, [])

  const loadRepos = useCallback(async () => {
    try {
      const data = await api<Repo[]>('/repos')
      setRepos(data)
      setRepoError('')
      if (selectedRepoId && !data.some((repo) => repo.id === selectedRepoId))
        setSelectedRepoId('')
    } catch (error) {
      setRepoError(asMessage(error))
    }
  }, [selectedRepoId])

  const loadGraph = useCallback(async (repoId: string) => {
    if (!repoId) {
      setGraph(null)
      sourceRequestRef.current += 1
      setSelectedNode(null)
      setSelectedEdge(null)
      setSourceTarget(null)
      setSource(null)
      return
    }
    setGraphBusy(true)
    setGraphError('')
    sourceRequestRef.current += 1
    setSelectedNode(null)
    setSelectedEdge(null)
    setSourceTarget(null)
    setSource(null)
    try {
      setGraph(await api<Graph>(`/repos/${encodeURIComponent(repoId)}/graph`))
    } catch (error) {
      setGraph(null)
      setGraphError(asMessage(error))
    } finally {
      setGraphBusy(false)
    }
  }, [])

  const loadTasks = useCallback(
    async (nextPage = page, nextStatus = statusFilter) => {
      setTasksBusy(true)
      setTasksError('')
      try {
        const params = new URLSearchParams({
          page: String(nextPage),
          page_size: String(PAGE_SIZE),
        })
        if (nextStatus) params.set('status', nextStatus)
        setTasks(await api<TaskPage>(`/tasks?${params}`))
      } catch (error) {
        setTasksError(asMessage(error))
      } finally {
        setTasksBusy(false)
      }
    },
    [page, statusFilter],
  )

  const loadTask = useCallback(async (taskId: string) => {
    if (!taskId) {
      setActiveTask(null)
      return
    }
    setDetailBusy(true)
    try {
      const task = await api<Task>(`/tasks/${encodeURIComponent(taskId)}`)
      if (repos.some((repo) => repo.id === task.repo_id)) {
        repoRefreshAttempts.current.delete(task.repo_id)
      } else if (!repoRefreshAttempts.current.has(task.repo_id)) {
        repoRefreshAttempts.current.add(task.repo_id)
        setRepos(await api<Repo[]>('/repos'))
      }
      setActiveTask(task)
      setActionError('')
      setGoalDraft(task.goal?.goal ?? '')
      setAcceptanceDraft(task.goal?.acceptance.join('\n') ?? '')
      setNonGoalsDraft(task.goal?.non_goals?.join('\n') ?? '')
      setClarificationDrafts(
        task.goal?.clarifications?.map((item) => item.answer) ?? [],
      )
      setScopeDraft(task.plan?.scope.join('\n') ?? '')
      setConstraintsDraft(task.plan?.constraints.join('\n') ?? '')
      setChecksDraft(JSON.stringify(task.plan?.checks ?? [], null, 2))
    } catch (error) {
      setActiveTask(null)
      setActionError(asMessage(error))
    } finally {
      setDetailBusy(false)
    }
  }, [repos])

  useEffect(() => {
    void loadHealth()
    void loadRepos()
  }, [loadHealth, loadRepos])
  useEffect(() => {
    if (selectedRepoId) void loadGraph(selectedRepoId)
    else {
      setGraph(null)
      setSelectedNode(null)
    }
  }, [selectedRepoId, loadGraph])
  useEffect(() => {
    void loadTasks(page, statusFilter)
  }, [loadTasks, page, statusFilter])
  useEffect(() => {
    void loadTask(selectedTaskId)
  }, [selectedTaskId, loadTask])

  useEffect(() => {
    if (!selectedTaskId) return
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') updateUrl({ task: null })
    }
    window.addEventListener('keydown', closeOnEscape)
    return () => window.removeEventListener('keydown', closeOnEscape)
  }, [selectedTaskId])

  useEffect(() => {
    if (
      !activeTask ||
      !['aligning_goal', 'aligning_plan', 'running', 'publishing'].includes(
        activeTask.status,
      )
    )
      return
    let timer: number | undefined
    const stream = new EventSource(
      `/api/tasks/${encodeURIComponent(activeTask.id)}/events`,
    )
    streamRef.current = stream
    stream.addEventListener('update', () => {
      void loadTask(activeTask.id)
      void loadTasks()
    })
    stream.onerror = () => {
      stream.close()
      timer = window.setInterval(() => {
        void loadTask(activeTask.id)
        void loadTasks()
      }, 3500)
    }
    return () => {
      stream.close()
      if (timer) window.clearInterval(timer)
      streamRef.current = null
    }
  }, [activeTask?.id, activeTask?.status, loadTask, loadTasks])

  const visibleNodes = useMemo<Node[]>(() => {
    if (!graph) return []
    const columns = new Map<string, number>()
    return graph.nodes.map((node) => {
      const column = columns.get(node.kind) ?? 0
      columns.set(node.kind, column + 1)
      const kinds = [...new Set(graph.nodes.map((item) => item.kind))]
      return {
        id: node.id,
        type: 'architecture',
        position: {
          x: kinds.indexOf(node.kind) * 250 + 34,
          y: column * 112 + 32,
        },
        data: {
          label: node.label,
          kind: node.kind,
          path: node.path,
          active: selectedNode?.id === node.id,
        },
      }
    })
  }, [graph, selectedNode])
  const visibleEdges = useMemo<Edge[]>(
    () =>
      (graph?.edges ?? []).map((edge, i) => ({
        id: `graph-edge-${i}`,
        source: edge.source,
        target: edge.target,
        label: relationshipLabel(edge.kind),
        title: [
          relationshipLabel(edge.kind),
          `${edge.path}:${edge.line}`,
          edge.confidence,
          edge.pattern ? `匹配模式 ${edge.pattern}` : '',
          edge.request_method ? `请求方法 ${edge.request_method}` : '',
        ].filter(Boolean).join(' · '),
        animated: false,
        style: {
          stroke: selectedEdge === edge ? '#28744e' : '#8d9a91',
          strokeWidth: selectedEdge === edge ? 2.4 : 1.4,
          strokeDasharray: edge.reachable === false || edge.kind.startsWith('possible_') ? '5 3' : undefined,
          cursor: 'pointer',
        },
        labelStyle: { fill: '#435b4a', fontSize: 10 },
        labelBgStyle: { fill: '#fbfcfa', fillOpacity: 0.95 },
        labelBgPadding: [4, 2] as [number, number],
      })),
    [graph, selectedEdge],
  )
  const selectedHandlerEdges = useMemo(
    () =>
      selectedEdge && graph
        ? handlerEdgesFor(selectedEdge, graph.edges)
        : [],
    [graph, selectedEdge],
  )

  const handleRepoSelect = (repoId: string) => {
    sourceRequestRef.current += 1
    setSelectedNode(null)
    setSelectedEdge(null)
    setSourceTarget(null)
    setSource(null)
    setSelectedRepoId(repoId)
    updateUrl({ repo: repoId || null, task: null })
  }

  async function importRepo(event: React.FormEvent) {
    event.preventDefault()
    if (importInFlight.current || !repoUrl.trim()) return
    importInFlight.current = true
    setImportBusy(true)
    setImportError('')
    try {
      const repo = await api<Repo>('/repos', {
        method: 'POST',
        body: JSON.stringify({ url: repoUrl.trim(), branch: branch.trim() }),
      })
      await loadRepos()
      setRepos((existing) =>
        existing.some((item) => item.id === repo.id)
          ? existing
          : [repo, ...existing],
      )
      handleRepoSelect(repo.id)
      setBranch('')
    } catch (error) {
      setImportError(asMessage(error))
      repoUrlField.current?.focus()
    } finally {
      importInFlight.current = false
      setImportBusy(false)
    }
  }

  async function createTask(event: React.FormEvent) {
    event.preventDefault()
    await submitTask()
  }

  async function submitTask() {
    if (!selectedRepo || !taskRequest.trim()) return
    setTaskBusy(true)
    setActionError('')
    try {
      const task = await api<Task>('/tasks', {
        method: 'POST',
        body: JSON.stringify({
          repo_id: selectedRepo.id,
          request: taskRequest.trim(),
          ...(selectedNode ? { node_id: selectedNode.id } : {}),
        }),
      })
      setTaskRequest('')
      updateUrl({ task: task.id, repo: selectedRepo.id })
      await loadTask(task.id)
      await loadTasks(1, statusFilter)
    } catch (error) {
      setActionError(asMessage(error))
    } finally {
      setTaskBusy(false)
    }
  }

  async function confirmGoal(event: React.FormEvent) {
    event.preventDefault()
    if (!activeTask) return
    const acceptance = acceptanceDraft
      .split('\n')
      .map((item) => item.trim())
      .filter(Boolean)
    const clarifications =
      activeTask.goal?.clarifications?.map((item, index) => ({
        question: item.question,
        answer: clarificationDrafts[index]?.trim() ?? '',
      })) ?? []
    if (!goalDraft.trim() || acceptance.length === 0) {
      setActionError('请填写目标，并至少添加一条可验证的验收条件。')
      return
    }
    if (clarifications.some((item) => !item.answer)) {
      setActionError('请先回答所有澄清问题，再确认目标。')
      return
    }
    setTaskBusy(true)
    setActionError('')
    try {
      await api(`/tasks/${encodeURIComponent(activeTask.id)}/goal`, {
        method: 'POST',
        body: JSON.stringify({
          version: activeTask.version,
          goal: {
            goal: goalDraft.trim(),
            acceptance,
            non_goals: nonGoalsDraft
              .split('\n')
              .map((item) => item.trim())
              .filter(Boolean),
            clarifications,
          },
        }),
      })
      await loadTask(activeTask.id)
      await loadTasks()
    } catch (error) {
      await handleTaskActionError(error, activeTask.id)
    } finally {
      setTaskBusy(false)
    }
  }

  async function confirmPlan(event: React.FormEvent) {
    event.preventDefault()
    if (!activeTask) return
    let checks: Plan['checks']
    try {
      const parsed: unknown = JSON.parse(checksDraft)
      if (!Array.isArray(parsed) || parsed.length === 0)
        throw new Error('至少保留一项验证检查。')
      for (const [index, check] of parsed.entries()) {
        if (!check || typeof check !== 'object' || Array.isArray(check))
          throw new Error(`第 ${index + 1} 项检查必须是对象。`)
        if (typeof check.name !== 'string' || !check.name.trim())
          throw new Error(`第 ${index + 1} 项检查缺少名称。`)
        if (
          !['python', 'node', 'fullstack', 'playwright'].includes(
            String(check.profile),
          )
        )
          throw new Error(
            `第 ${index + 1} 项检查的 profile 必须是 python、node、fullstack 或 playwright。`,
          )
        if (typeof check.strategy !== 'string' || !check.strategy.trim())
          throw new Error(`第 ${index + 1} 项检查缺少验证策略。`)
        if (typeof check.command !== 'string')
          throw new Error(`第 ${index + 1} 项检查的 command 必须是文本。`)
        if (
          check.setup_command !== undefined &&
          typeof check.setup_command !== 'string'
        )
          throw new Error(`第 ${index + 1} 项检查的 setup_command 必须是文本。`)
        if (
          !Array.isArray(check.acceptance) ||
          check.acceptance.some(
            (item: unknown) =>
              typeof item !== 'number' ||
              item < 1 ||
              item > (activeTask.goal?.acceptance.length ?? 0),
          )
        )
          throw new Error(
            `第 ${index + 1} 项检查的 acceptance 必须是有效的 1 起始验收条件索引。`,
          )
        if (
          check.timeout_seconds !== undefined &&
          (typeof check.timeout_seconds !== 'number' ||
            check.timeout_seconds < 15 ||
            check.timeout_seconds > 1200)
        )
          throw new Error(
            `第 ${index + 1} 项检查的 timeout_seconds 必须在 15 到 1200 之间。`,
          )
        if (
          check.environment !== undefined &&
          (!check.environment ||
            typeof check.environment !== 'object' ||
            Array.isArray(check.environment))
        )
          throw new Error(
            `第 ${index + 1} 项检查的 environment 必须是 JSON 对象。`,
          )
      }
      checks = parsed as Plan['checks']
    } catch (error) {
      setActionError(
        error instanceof Error ? error.message : '验证组合 JSON 格式无效。',
      )
      return
    }
    const plan: Plan = {
      scope: scopeDraft
        .split('\n')
        .map((item) => item.trim())
        .filter(Boolean),
      constraints: constraintsDraft
        .split('\n')
        .map((item) => item.trim())
        .filter(Boolean),
      checks,
    }
    if (plan.scope.length === 0 || plan.checks.length === 0) {
      setActionError('执行范围和验证项都需要至少一项。')
      return
    }
    setTaskBusy(true)
    setActionError('')
    try {
      await api(`/tasks/${encodeURIComponent(activeTask.id)}/plan`, {
        method: 'POST',
        body: JSON.stringify({ version: activeTask.version, plan }),
      })
      await loadTask(activeTask.id)
      await loadTasks()
    } catch (error) {
      await handleTaskActionError(error, activeTask.id)
    } finally {
      setTaskBusy(false)
    }
  }

  async function retryTask() {
    if (!activeTask) return
    setTaskBusy(true)
    setActionError('')
    try {
      await api(`/tasks/${encodeURIComponent(activeTask.id)}/retry`, {
        method: 'POST',
        body: JSON.stringify({ version: activeTask.version }),
      })
      await loadTask(activeTask.id)
      await loadTasks()
    } catch (error) {
      await handleTaskActionError(error, activeTask.id)
    } finally {
      setTaskBusy(false)
    }
  }

  async function publishTask() {
    if (!activeTask) return
    setTaskBusy(true)
    setActionError('')
    try {
      await api(`/tasks/${encodeURIComponent(activeTask.id)}/publish`, {
        method: 'POST',
        body: JSON.stringify({ version: activeTask.version }),
      })
      await loadTask(activeTask.id)
      await loadTasks()
    } catch (error) {
      await handleTaskActionError(error, activeTask.id)
    } finally {
      setTaskBusy(false)
    }
  }

  async function reviseTaskPlan() {
    if (!activeTask) return
    setTaskBusy(true)
    setActionError('')
    try {
      await api(`/tasks/${encodeURIComponent(activeTask.id)}/revise-plan`, {
        method: 'POST',
        body: JSON.stringify({ version: activeTask.version }),
      })
      await loadTask(activeTask.id)
      await loadTasks()
    } catch (error) {
      await handleTaskActionError(error, activeTask.id)
    } finally {
      setTaskBusy(false)
    }
  }

  async function handleTaskActionError(error: unknown, taskId: string) {
    if (error instanceof ApiError && error.status === 409) {
      await loadTask(taskId)
      setActionError('任务已被更新，已载入最新版本。请检查内容后重新确认。')
      return
    }
    setActionError(asMessage(error))
  }

  const openLocation = async (label: string, path: string, line: number) => {
    if (!selectedRepoId) return
    const requestId = ++sourceRequestRef.current
    setSourceTarget({ label, path, line })
    setSourceError('')
    setSource(null)
    if (!path) {
      setSourceBusy(false)
      return
    }
    setSourceBusy(true)
    try {
      const params = new URLSearchParams({
        path,
        line: String(line || 1),
      })
      const result = await api<{ path: string; content: string; start_line: number }>(
        `/repos/${encodeURIComponent(selectedRepoId)}/source?${params}`,
      )
      if (sourceRequestRef.current === requestId) setSource(result)
    } catch (error) {
      if (sourceRequestRef.current === requestId) setSourceError(asMessage(error))
    } finally {
      if (sourceRequestRef.current === requestId) setSourceBusy(false)
    }
  }

  const openSource = (node: GraphNode) => {
    setSelectedNode(node)
    setSelectedEdge(null)
    void openLocation(node.label, node.path, node.line)
  }

  const openWinningDeclaration = (path: string, line: number) => {
    setSelectedNode(null)
    setSelectedEdge(null)
    void openLocation('先匹配的路由声明', path, line)
  }

  const openGraphEdge = (edge: GraphEdge) => {
    setSelectedEdge(edge)
    void openLocation(`${relationshipLabel(edge.kind)} 关系证据`, edge.path, edge.line)
  }

  const changePage = (next: number) =>
    updateUrl({ page: String(Math.max(1, next)) })
  const changeFilter = (value: string) =>
    updateUrl({ status: value || null, page: '1' })

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#workspace" aria-label="Shuttle 工作台">
          <span className="brand-mark">
            <Workflow size={19} strokeWidth={2.3} />
          </span>
          <span>
            Shuttle<span className="brand-dot">.</span>
          </span>
        </a>
        <div className="workspace-label">工作区</div>
        <button
          className="nav-item active"
          onClick={() =>
            document
              .getElementById('workspace')
              ?.scrollIntoView({ behavior: 'smooth' })
          }
        >
          <Workflow size={17} />
          <span>仓库结构</span>
          <span className="nav-current" />
        </button>
        <button
          className="nav-item"
          onClick={() =>
            document
              .getElementById('tasks-section')
              ?.scrollIntoView({ behavior: 'smooth' })
          }
        >
          <Activity size={17} />
          <span>任务记录</span>
          <span className="nav-count">{tasks.total}</span>
        </button>
        <div className="sidebar-bottom">
          <div className="service-state">
            <span
              className={`service-pulse ${health && health.sdk.ok ? 'online' : ''}`}
            />
            <div>
              <b>{health?.sdk.ok ? 'SDK 已连接' : '等待服务'}</b>
              <small>
                {health?.sdk.message || healthError || '正在检查运行状态'}
              </small>
            </div>
            <button
              aria-label="刷新服务状态"
              className="icon-button small"
              onClick={() => void loadHealth()}
            >
              <RefreshCw size={14} className={healthBusy ? 'spin' : ''} />
            </button>
          </div>
          <div className="profile">
            <div className="profile-avatar">S</div>
            <div>
              <b>本地工作区</b>
              <small>代码审阅与执行</small>
            </div>
            <ChevronDown size={15} />
          </div>
        </div>
      </aside>

      <main className="main-area" id="workspace">
        <header className="topbar">
          <div className="breadcrumb">
            <span>工作区</span>
            <ChevronRight size={14} />
            <b>{selectedRepo?.name || '仓库分析'}</b>
          </div>
          <div className="topbar-right">
            <div className="dependency-status" aria-label="运行依赖状态">
              {(
                [
                  ['SDK', health?.sdk],
                  ['Docker', health?.docker],
                  ['GitHub', health?.github],
                ] as const
              ).map(([name, part]) => (
                <span
                  className={`dependency-item ${part?.ok ? 'is-ready' : ''}`}
                  key={name}
                  title={part?.message || healthError || `${name} 状态检查中`}
                >
                  <i />
                  {name}
                </span>
              ))}
            </div>
            <button
              className="mobile-menu icon-button"
              aria-label="刷新数据"
              onClick={() => {
                void loadHealth()
                void loadRepos()
                void loadTasks()
              }}
            >
              <RefreshCw size={16} />
            </button>
          </div>
        </header>

        <div className="page-content">
          {!selectedRepo ? (
            <section className="welcome-section">
              <div className="welcome-copy">
                <div className="welcome-symbol">
                  <Workflow size={23} />
                </div>
                <h1>
                  让代码库变得
                  <br />
                  <span>可读、可验证。</span>
                </h1>
                <p>
                  从仓库结构开始。对齐要做的事，再带着清楚的检查依据交付改动。
                </p>
              </div>
              <form className="import-panel" onSubmit={importRepo}>
                <div className="panel-head">
                  <div>
                    <h2>连接一个 GitHub 仓库</h2>
                    <p id="repo-url-hint">请粘贴 GitHub 仓库的 HTTPS 地址，分支留空使用默认分支。</p>
                  </div>
                  <GitBranch size={18} />
                </div>
                <label htmlFor="repo-url">仓库地址</label>
                <div className="input-with-icon">
                  <GitBranch size={16} />
                  <input
                    id="repo-url"
                    ref={repoUrlField}
                    aria-label="仓库地址"
                    aria-describedby={importError ? 'repo-url-hint import-error' : 'repo-url-hint'}
                    value={repoUrl}
                    onChange={(event) => setRepoUrl(event.target.value)}
                    placeholder="https://github.com/org/project"
                    required
                  />
                </div>
                <label htmlFor="branch-input">
                  分支 <span className="optional">可选</span>
                </label>
                <input
                  className="text-input"
                  id="branch-input"
                  value={branch}
                  onChange={(event) => setBranch(event.target.value)}
                  placeholder="默认分支"
                />
                {importError && (
                  <div className="inline-error" id="import-error" role="alert">
                    <AlertCircle size={15} />
                    <span>{importError}</span>
                    <button type="submit" disabled={importBusy || !repoUrl.trim()}>
                      重试
                    </button>
                  </div>
                )}
                <button
                  className="button primary import-button"
                  disabled={importBusy || !repoUrl.trim()}
                >
                  {importBusy ? (
                    <>
                      <LoaderCircle size={16} className="spin" /> 正在拉取仓库…
                    </>
                  ) : (
                    <>
                      拉取并分析 <ArrowRight size={16} />
                    </>
                  )}
                </button>
                <div className="import-note">
                  <ShieldCheck size={14} /> 导入时只读，确认执行后才写入改动
                </div>
              </form>
              {repoError && (
                <div className="recent-repos inline-error" role="alert">
                  <span>仓库列表加载失败。{repoError}</span>
                  <button type="button" onClick={() => void loadRepos()}>重新加载列表</button>
                </div>
              )}
              {repos.length > 0 && (
                <div className="recent-repos">
                  <div className="subsection-title">最近分析的仓库</div>
                  {repos.map((repo) => (
                    <button
                      key={repo.id}
                      className="repo-row"
                      onClick={() => handleRepoSelect(repo.id)}
                    >
                      <span className="repo-icon">
                        <GitBranch size={15} />
                      </span>
                      <span className="repo-name">
                        <b>{repo.name}</b>
                        <small>{repo.url}</small>
                      </span>
                      <span className="repo-branch">{repo.branch}</span>
                      <ChevronRight size={15} />
                    </button>
                  ))}
                </div>
              )}
            </section>
          ) : (
            <>
              <section className="repo-heading">
                <div className="repo-heading-left">
                  <button
                    className="back-link"
                    onClick={() => handleRepoSelect('')}
                  >
                    <ArrowLeft size={15} /> 所有仓库
                  </button>
                  <div className="repo-title-line">
                    <div className="repo-large-icon">
                      <GitBranch size={21} />
                    </div>
                    <div>
                      <h1>{selectedRepo.name}</h1>
                      <a
                        href={selectedRepo.url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {selectedRepo.url.replace('https://', '')}{' '}
                        <ExternalLink size={12} />
                      </a>
                    </div>
                  </div>
                </div>
                <div className="repo-metadata">
                  <span>
                    <GitBranch size={14} />
                    {selectedRepo.branch}
                  </span>
                  <span>
                    <GitCommitHorizontal size={15} />
                    {selectedRepo.commit.slice(0, 8)}
                  </span>
                  <button
                    className="icon-button"
                    aria-label="重新加载架构图"
                    onClick={() => void loadGraph(selectedRepo.id)}
                  >
                    <RefreshCw size={15} className={graphBusy ? 'spin' : ''} />
                  </button>
                </div>
              </section>

              <section className="graph-section panel">
                <div className="section-header">
                  <div>
                    <div className="section-title">
                      <h2>系统结构</h2>
                      <span className="live-tag">
                        <span />
                        架构图
                      </span>
                    </div>
                    <p>点击节点或连线查看源码证据，也可以从所选节点开始描述改动。</p>
                  </div>
                  <div className="graph-tools">
                    <span className="node-count">
                      {graph?.nodes.length ?? 0} 个组件
                    </span>
                    <button
                      className="text-button"
                      onClick={() => void loadGraph(selectedRepo.id)}
                    >
                      <RefreshCw size={14} />
                      刷新
                    </button>
                  </div>
                </div>
                {graphBusy ? (
                  <div className="graph-state">
                    <LoaderCircle className="spin" size={22} />
                    <span>正在读取仓库结构…</span>
                  </div>
                ) : graphError ? (
                  <div className="graph-state error-state">
                    <AlertCircle size={20} />
                    <div>
                      <b>架构图加载失败</b>
                      <span>{graphError}</span>
                      <button
                        className="button secondary"
                        onClick={() => void loadGraph(selectedRepo.id)}
                      >
                        重试
                      </button>
                    </div>
                  </div>
                ) : graph?.nodes.length ? (
                  <div className="graph-canvas" aria-label="仓库架构依赖关系图">
                    <ReactFlow
                      nodes={visibleNodes}
                      edges={visibleEdges}
                      nodeTypes={nodeTypes}
                      fitView
                      fitViewOptions={{ padding: 0.22 }}
                      minZoom={0.3}
                      maxZoom={1.7}
                      onNodeClick={(_, node) => {
                        const found = graph.nodes.find(
                          (item) => item.id === node.id,
                        )
                        if (found) void openSource(found)
                      }}
                      onEdgeClick={(_, edge) => {
                        const edgeIndex = Number(edge.id.replace('graph-edge-', ''))
                        const found = graph.edges[edgeIndex]
                        if (!found) return
                        openGraphEdge(found)
                      }}
                    >
                      <Background color="#dce2dc" gap={24} size={1} />
                      <Controls
                        position="bottom-right"
                        showInteractive={false}
                      />
                    </ReactFlow>
                    <div className="graph-legend">
                      <span>
                        <i className="legend-dot green" />
                        入口
                      </span>
                      <span>
                        <i className="legend-dot blue" />
                        模块
                      </span>
                      <span>
                        <i className="legend-line" />
                        依赖关系
                      </span>
                    </div>
                  </div>
                ) : (
                  <div className="graph-state empty-graph">
                    <Workflow size={22} />
                    <span>这个仓库还没有可展示的依赖关系。</span>
                  </div>
                )}
              </section>

              {sourceTarget && (
                <section className="source-panel panel">
                  <div className="source-head">
                    <div className="source-title">
                      <FileCode2 size={17} />
                      <div>
                        <b>{sourceTarget.label}</b>
                        <small>
                          {sourceTarget.path
                            ? `${sourceTarget.path}:${sourceTarget.line}`
                            : '无直接源码位置'}
                        </small>
                      </div>
                    </div>
                    <div className="source-actions">
                      <button
                        className="button secondary small-button"
                        onClick={() =>
                          document.getElementById('task-request')?.focus()
                        }
                      >
                        <Sparkles size={14} />
                        {selectedNode?.path ? '基于此文件提需求' : '基于此节点提需求'}
                      </button>
                      <button
                        className="icon-button"
                        aria-label="关闭源码"
                        onClick={() => {
                          sourceRequestRef.current += 1
                          setSelectedNode(null)
                          setSelectedEdge(null)
                          setSourceTarget(null)
                          setSource(null)
                        }}
                      >
                        <X size={16} />
                      </button>
                    </div>
                  </div>
                  {selectedEdge && graph && (
                    <div className="graph-edge-details">
                      <div>
                        <b>{relationshipLabel(selectedEdge.kind)}</b>
                        <RoutePrecedence edge={selectedEdge} onOpen={openWinningDeclaration} />
                        <span>
                          {selectedEdge.confidence} 置信度 · {selectedEdge.path}:{selectedEdge.line}
                          {selectedEdge.request_method && ` · ${selectedEdge.request_method} 请求`}
                        </span>
                        {selectedEdge.pattern && (
                          <code className="graph-route-pattern">
                            {edgeKind(selectedEdge.kind) === 'calls_api'
                              ? '客户端路径'
                              : '服务端匹配模式'}{' '}
                            {selectedEdge.pattern}{selectedEdge.pattern_uncertain && '（参数范围待运行时确认）'}
                          </code>
                        )}
                      </div>
                      <button
                        className="small-button secondary"
                        onClick={() => {
                          const endpoint = graph.nodes.find((node) => node.id === selectedEdge.source)
                          if (endpoint) openSource(endpoint)
                        }}
                      >
                        打开关系起点
                      </button>
                      <button
                        className="small-button secondary"
                        onClick={() => {
                          const endpoint = graph.nodes.find((node) => node.id === selectedEdge.target)
                          if (endpoint) openSource(endpoint)
                        }}
                      >
                        打开关系终点
                      </button>
                      {selectedHandlerEdges.length > 0 && (
                        <div className="graph-edge-handlers">
                          <b>
                            {edgeKind(selectedEdge.kind) === 'calls_api'
                              ? '服务端候选处理器'
                              : '对应处理器'}
                          </b>
                          {selectedHandlerEdges.map(
                            (handlerEdge, index) => {
                              const handler = graph.nodes.find(
                                (node) => node.id === handlerEdge.target,
                              )
                              return (
                                <div
                                  className="graph-edge-handler"
                                  key={`${handlerEdge.pattern ?? handlerEdge.target}:${index}`}
                                >
                                  <span>
                                    <code>
                                      {relationshipLabel(handlerEdge.kind)} ·{' '}
                                      {handlerEdge.pattern ?? '未提供独立路由模式'}
                                    </code>
                                    {handler && (
                                      <small>
                                        {handler.label} · {handler.path}:{handler.line}
                                      </small>
                                    )}
                                  </span>
                                  <button
                                    disabled={!handler?.path}
                                    onClick={() => handler && openSource(handler)}
                                  >
                                    打开处理器
                                  </button>
                                </div>
                              )
                            },
                          )}
                          {hasOverlappingRoutePatterns(selectedEdge, graph.edges) && (
                            <span className="graph-pattern-hint">
                              此路径对应多条规则。请核对匹配模式；多个模式均匹配时，Django 使用最先匹配的声明。
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                  {selectedNode && graph && (
                    <div className="graph-related-edges">
                      <b>节点关联关系</b>
                      {graph.edges
                        .filter(
                          (edge) =>
                            edge.source === selectedNode.id ||
                            edge.target === selectedNode.id,
                        )
                        .map((edge, index) => {
                          const handlerEdges = handlerEdgesFor(edge, graph.edges)
                          const isHandlerEdge = edgeKind(edge.kind).startsWith('handles_')
                          const sourceNode = graph.nodes.find(
                            (node) => node.id === edge.source,
                          )
                          const targetNode = graph.nodes.find(
                            (node) => node.id === edge.target,
                          )
                          return (
                            <div
                              className="graph-related-edge"
                              role="group"
                              aria-label={`${relationshipLabel(edge.kind)}${edge.request_method ? ` · ${edge.request_method}` : ''}`}
                              key={`${edge.path}:${edge.line}:${edge.kind}:${index}`}
                            >
                              <span>
                                {relationshipLabel(edge.kind)}
                                {edge.request_method && ` · ${edge.request_method}`}
                                {` · ${edge.confidence} · ${edge.path}:${edge.line}`}
                                {edge.pattern && (
                                  <code className="graph-related-pattern">
                                    {edgeKind(edge.kind) === 'calls_api'
                                      ? '客户端路径'
                                      : '匹配模式'}{' '}
                                    {edge.pattern}{edge.pattern_uncertain && '（参数范围待运行时确认）'}
                                  </code>
                                )}
                              </span>
                              <RoutePrecedence edge={edge} onOpen={openWinningDeclaration} />
                              <button onClick={() => openGraphEdge(edge)}>
                                定位关系证据
                              </button>
                              {sourceNode && (
                                <button onClick={() => openSource(sourceNode)}>
                                  打开声明端
                                </button>
                              )}
                              {!isHandlerEdge && targetNode && (
                                <button onClick={() => openSource(targetNode)}>
                                  打开关联端
                                </button>
                              )}
                              {handlerEdges.map((handlerEdge, handlerIndex) => {
                                const handler = graph.nodes.find(
                                  (node) => node.id === handlerEdge.target,
                                )
                                if (!handler) return null
                                return (
                                  <button
                                    className="graph-handler-link"
                                    key={`${handlerEdge.pattern ?? handler.id}:${handlerIndex}`}
                                    onClick={() => openSource(handler)}
                                  >
                                    {handlerEdge.pattern
                                      ? `${relationshipLabel(handlerEdge.kind)} · ${handlerEdge.pattern} → `
                                      : `${relationshipLabel(handlerEdge.kind)} → `}
                                    {handler.label}
                                  </button>
                                )
                              })}
                            </div>
                          )
                        })}
                      {!graph.edges.some(
                        (edge) =>
                          edge.source === selectedNode.id ||
                          edge.target === selectedNode.id,
                      ) && <span>暂无关联关系</span>}
                    </div>
                  )}
                  {sourceBusy ? (
                    <div className="source-state">
                      <LoaderCircle size={16} className="spin" />
                      正在读取源码…
                    </div>
                  ) : sourceError ? (
                    <div className="inline-error source-error">
                      <AlertCircle size={15} />
                      {sourceError}
                      <button onClick={() => void openLocation(sourceTarget.label, sourceTarget.path, sourceTarget.line)}>
                        重试
                      </button>
                    </div>
                  ) : source ? (
                    <pre className="source-code">
                      <code>
                        {source.content.split('\n').map((line, index) => (
                          <span
                            key={`${source.start_line + index}-${line}`}
                            className={
                              source.start_line + index === sourceTarget.line
                                ? 'highlight-line'
                                : ''
                            }
                          >
                            <i>{source.start_line + index}</i>
                            {line || ' '}
                          </span>
                        ))}
                      </code>
                    </pre>
                  ) : (
                    <div className="source-state">
                      该节点没有直接源码位置，请从关联关系中选择声明或调用证据。
                    </div>
                  )}
                </section>
              )}

              <section className="task-compose panel">
                <div className="compose-heading">
                  <div className="compose-mark">
                    <Sparkles size={17} />
                  </div>
                  <div>
                    <h2>描述你想要的改动</h2>
                    <p>先讨论目标，再确认执行范围和验证计划。</p>
                  </div>
                </div>
                <form onSubmit={createTask}>
                  <label className="sr-only" htmlFor="task-request">
                    修改需求
                  </label>
                  <textarea
                    id="task-request"
                    value={taskRequest}
                    onChange={(event) => setTaskRequest(event.target.value)}
                    placeholder={
                      selectedNode
                        ? `针对 ${selectedNode.path} 描述要修改的内容…`
                        : '例如：为请求层增加重试机制，并在网络恢复后继续执行。'
                    }
                    rows={3}
                  />
                  <div className="compose-footer">
                    <span>
                      {selectedNode ? (
                        <>
                          <Code2 size={14} />
                          关联文件：{selectedNode.path}
                        </>
                      ) : (
                        '目标会先整理成可确认的验收条件'
                      )}
                    </span>
                    <button
                      className="button primary"
                      disabled={taskBusy || !taskRequest.trim()}
                    >
                      {taskBusy ? (
                        <>
                          <LoaderCircle className="spin" size={15} /> 正在创建
                        </>
                      ) : (
                        <>
                          开始目标对齐 <ArrowRight size={15} />
                        </>
                      )}
                    </button>
                  </div>
                </form>
                {actionError && !activeTask && (
                  <div className="inline-error">
                    <AlertCircle size={15} />
                    {actionError}
                    <button
                      onClick={() => {
                        setActionError('')
                        void submitTask()
                      }}
                    >
                      重试
                    </button>
                  </div>
                )}
              </section>
            </>
          )}

          <section className="tasks-section" id="tasks-section">
            <div className="tasks-heading">
              <div>
                <div className="section-title">
                  <h2>最近任务</h2>
                  <span className="task-total">{tasks.total}</span>
                </div>
                <p>目标、执行过程和验证证据都留在这里。</p>
              </div>
              <div className="task-filters">
                <label className="filter-search">
                  <Search size={15} />
                  <select
                    aria-label="按任务状态筛选"
                    value={statusFilter}
                    onChange={(event) => changeFilter(event.target.value)}
                  >
                    <option value="">所有状态</option>
                    <option value="awaiting_goal">确认目标</option>
                    <option value="awaiting_plan">确认方案</option>
                    <option value="running">执行中</option>
                    <option value="ready">等待发布</option>
                    <option value="blocked">需要处理</option>
                    <option value="published">已创建 PR</option>
                  </select>
                  <ChevronDown size={13} />
                </label>
                <button
                  className="icon-button"
                  aria-label="刷新任务列表"
                  onClick={() => void loadTasks()}
                >
                  <RefreshCw size={15} className={tasksBusy ? 'spin' : ''} />
                </button>
              </div>
            </div>
            {tasksError ? (
              <div className="list-error">
                <AlertCircle size={17} />
                <span>{tasksError}</span>
                <button
                  className="button secondary small-button"
                  onClick={() => void loadTasks()}
                >
                  重试
                </button>
              </div>
            ) : tasksBusy && tasks.items.length === 0 ? (
              <div className="tasks-empty">
                <LoaderCircle size={18} className="spin" />
                正在加载任务…
              </div>
            ) : tasks.items.length === 0 ? (
              <div className="tasks-empty">
                <div className="empty-icon">
                  <Clock3 size={18} />
                </div>
                <b>
                  {statusFilter ? '没有符合条件的任务' : '任务记录会显示在这里'}
                </b>
                <span>
                  {statusFilter
                    ? '试试切换其他状态。'
                    : '完成一次目标对齐后，你可以在这里查看进度与检查结果。'}
                </span>
              </div>
            ) : (
              <div className="task-list">
                {tasks.items.map((task) => (
                  <button
                    key={task.id}
                    className={`task-row ${task.id === selectedTaskId ? 'selected' : ''}`}
                    onClick={() =>
                      updateUrl({ task: task.id, repo: task.repo_id })
                    }
                  >
                    <StatusDot status={task.status} />
                    <span className="task-row-main">
                      <b>{task.request}</b>
                      <small>
                        {task.id.slice(0, 10)} ·{' '}
                        {statusLabels[task.status] ?? task.status}
                      </small>
                    </span>
                    {task.history?.length > 0 && (
                      <span className="task-rounds">
                        {task.history.length} 轮检查
                      </span>
                    )}
                    <ChevronRight size={15} />
                  </button>
                ))}
              </div>
            )}
            {tasks.total > tasks.page_size && (
              <div className="pagination">
                <span>
                  第 {tasks.page} 页，共{' '}
                  {Math.ceil(tasks.total / tasks.page_size)} 页
                </span>
                <div>
                  <button
                    className="icon-button"
                    aria-label="上一页"
                    disabled={page <= 1}
                    onClick={() => changePage(page - 1)}
                  >
                    <ChevronLeft size={16} />
                  </button>
                  <button
                    className="icon-button"
                    aria-label="下一页"
                    disabled={page >= Math.ceil(tasks.total / tasks.page_size)}
                    onClick={() => changePage(page + 1)}
                  >
                    <ChevronRight size={16} />
                  </button>
                </div>
              </div>
            )}
          </section>
        </div>
      </main>

      {selectedTaskId && (
        <div
          className="drawer-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) updateUrl({ task: null })
          }}
        >
          <aside
            className="task-drawer"
            role="dialog"
            aria-modal="true"
            aria-labelledby="task-drawer-title"
          >
            <div className="drawer-header">
              <div>
                <span className="drawer-kicker">任务详情</span>
                <h2 id="task-drawer-title">
                  {activeTask
                    ? (statusLabels[activeTask.status] ?? activeTask.status)
                    : '正在读取任务'}
                </h2>
              </div>
              <button
                className="icon-button"
                aria-label="关闭任务详情"
                onClick={() => updateUrl({ task: null })}
              >
                <X size={18} />
              </button>
            </div>
            {detailBusy && !activeTask ? (
              <div className="drawer-loading">
                <LoaderCircle size={20} className="spin" />
                正在载入任务上下文…
              </div>
            ) : activeTask ? (
              <div className="drawer-body">
                <div className="task-request">
                  <StatusDot status={activeTask.status} />
                  <p>{activeTask.request}</p>
                  <small>
                    任务 {activeTask.id.slice(0, 12)} · 版本{' '}
                    {activeTask.version}
                  </small>
                  {activeTask.node_id && (
                    <div className="task-node-reference">
                      <span>关联架构节点</span>
                      <code>{activeTask.node_id}</code>
                    </div>
                  )}
                </div>
                {actionError && (
                  <div className="inline-error drawer-error">
                    <AlertCircle size={15} />
                    <span>{actionError}</span>
                    <button onClick={() => setActionError('')}>关闭</button>
                  </div>
                )}
                {activeTask.status === 'aligning_goal' && (
                  <div className="workflow-wait">
                    <LoaderCircle size={18} className="spin" />
                    <div>
                      <b>正在整理修改目标</b>
                      <span>完成后会显示目标与验收条件，请稍候。</span>
                    </div>
                  </div>
                )}
                {activeTask.status === 'awaiting_goal' && (
                  <form className="alignment-form" onSubmit={confirmGoal}>
                    <div className="step-heading">
                      <span>1</span>
                      <div>
                        <b>确认目标</b>
                        <small>先对齐要达到的结果，再进入执行方案。</small>
                      </div>
                    </div>
                    <label htmlFor="goal-draft">任务目标</label>
                    <textarea
                      id="goal-draft"
                      value={goalDraft}
                      onChange={(event) => setGoalDraft(event.target.value)}
                      rows={3}
                    />
                    <label htmlFor="acceptance-draft">
                      验收条件 <small>每行一条，结果应可验证</small>
                    </label>
                    <textarea
                      id="acceptance-draft"
                      value={acceptanceDraft}
                      onChange={(event) =>
                        setAcceptanceDraft(event.target.value)
                      }
                      rows={4}
                    />
                    {activeTask.goal?.clarifications?.map((item, index) => (
                      <div
                        className="clarification-field"
                        key={`${index}-${item.question}`}
                      >
                        <label htmlFor={`clarification-${index}`}>
                          需要确认 <small>回答后才能继续</small>
                        </label>
                        <p>{item.question}</p>
                        <input
                          id={`clarification-${index}`}
                          value={clarificationDrafts[index] ?? ''}
                          onChange={(event) =>
                            setClarificationDrafts((items) =>
                              items.map((answer, answerIndex) =>
                                answerIndex === index
                                  ? event.target.value
                                  : answer,
                              ),
                            )
                          }
                          placeholder="输入你的回答"
                        />
                      </div>
                    ))}
                    <label htmlFor="non-goals-draft">
                      本次不包含 <small>可选，每行一项</small>
                    </label>
                    <textarea
                      id="non-goals-draft"
                      value={nonGoalsDraft}
                      onChange={(event) => setNonGoalsDraft(event.target.value)}
                      rows={2}
                      placeholder="列出明确不在本次任务范围内的内容"
                    />
                    <button
                      className="button primary full-button"
                      disabled={taskBusy}
                    >
                      {taskBusy ? (
                        <LoaderCircle size={15} className="spin" />
                      ) : (
                        <>
                          确认目标 <ArrowRight size={15} />
                        </>
                      )}
                    </button>
                  </form>
                )}
                {activeTask.goal && (
                  <section className="confirmed-block">
                    <div className="block-title">
                      <CheckCircle2 size={16} />
                      <b>{goalConfirmed ? '已确认的目标' : '目标草案'}</b>
                      <span className={goalConfirmed ? 'confirmed-tag' : 'draft-tag'}>
                        {goalConfirmed ? '已确认' : '待确认'}
                      </span>
                    </div>
                    <p>{activeTask.goal.goal}</p>
                    <div className="acceptance-list">
                      {activeTask.goal.acceptance.map((item, index) => (
                        <div key={`${index}-${item}`}>
                          <span>{index + 1}</span>
                          {item}
                        </div>
                      ))}
                    </div>
                    {activeTask.goal.clarifications?.some(
                      (item) => item.answer.trim(),
                    ) && (
                      <div className="confirmed-clarifications">
                        <div className="mini-label">已确认的补充说明</div>
                        {activeTask.goal.clarifications
                          .filter((item) => item.answer.trim())
                          .map((item, index) => (
                            <div
                              className="confirmed-clarification"
                              key={`${index}-${item.question}`}
                            >
                              <b>{item.question}</b>
                              <span>{item.answer}</span>
                            </div>
                          ))}
                      </div>
                    )}
                    {activeTask.goal.non_goals &&
                      activeTask.goal.non_goals.length > 0 && (
                        <>
                          <div className="mini-label non-goals-label">
                            本次不包含
                          </div>
                          <div className="non-goals-list">
                            {activeTask.goal.non_goals.map((item, index) => (
                              <span key={`${index}-${item}`}>{item}</span>
                            ))}
                          </div>
                        </>
                      )}
                  </section>
                )}
                {activeTask.status === 'aligning_plan' && (
                  <div className="workflow-wait">
                    <LoaderCircle size={18} className="spin" />
                    <div>
                      <b>正在制定执行方案</b>
                      <span>方案就绪后，你可以检查范围、约束和验证组合。</span>
                    </div>
                  </div>
                )}
                {activeTask.status === 'awaiting_plan' && activeTask.plan && (
                  <form className="alignment-form" onSubmit={confirmPlan}>
                    <div className="step-heading">
                      <span>2</span>
                      <div>
                        <b>确认执行方案</b>
                        <small>核对会改什么、遵守什么，以及如何验证。</small>
                      </div>
                    </div>
                    <label htmlFor="scope-draft">
                      执行范围 <small>每行一项</small>
                    </label>
                    <textarea
                      id="scope-draft"
                      value={scopeDraft}
                      onChange={(event) => setScopeDraft(event.target.value)}
                      rows={3}
                    />
                    <label htmlFor="constraints-draft">
                      执行约束 <small>每行一项</small>
                    </label>
                    <textarea
                      id="constraints-draft"
                      value={constraintsDraft}
                      onChange={(event) =>
                        setConstraintsDraft(event.target.value)
                      }
                      rows={3}
                    />
                    <VerificationPlan checks={activeTask.plan.checks} />
                    <label className="checks-editor" htmlFor="checks-draft">
                      验证项配置 JSON <small>可新增、删除或修改检查</small>
                      <textarea
                        id="checks-draft"
                        aria-label="验证项配置 JSON"
                        spellCheck={false}
                        value={checksDraft}
                        onChange={(event) => setChecksDraft(event.target.value)}
                        rows={Math.max(
                          8,
                          Math.min(18, checksDraft.split('\n').length),
                        )}
                      />
                      <span>
                        支持 setup_command 和
                        timeout_seconds（15–1200）；acceptance 使用从 1
                        开始的验收条件索引。environment 可填写
                        Python、Node、浏览器、视口、数据库和 flags。profile 支持
                        python、node、fullstack、playwright。
                        自定义验收脚本可通过 baseline_files 声明，填写仓库相对文件路径。
                      </span>
                    </label>
                    <button
                      className="button primary full-button"
                      disabled={taskBusy}
                    >
                      {taskBusy ? (
                        <LoaderCircle size={15} className="spin" />
                      ) : (
                        <>
                          确认方案并执行 <ArrowRight size={15} />
                        </>
                      )}
                    </button>
                  </form>
                )}
                {activeTask.plan &&
                  !['awaiting_goal', 'aligning_goal'].includes(
                    activeTask.status,
                  ) &&
                  activeTask.status !== 'awaiting_plan' && (
                    <section className="confirmed-block">
                      <div className="block-title">
                        <CheckCircle2 size={16} />
                        <b>执行范围与验证计划</b>
                      </div>
                      <ul className="plain-list">
                        {activeTask.plan.scope.map((item, i) => (
                          <li key={`${i}-${item}`}>{item}</li>
                        ))}
                      </ul>
                      {activeTask.plan.constraints.length > 0 && (
                        <>
                          <div className="mini-label">执行约束</div>
                          <ul className="plain-list muted-list">
                            {activeTask.plan.constraints.map((item, i) => (
                              <li key={`${i}-${item}`}>{item}</li>
                            ))}
                          </ul>
                        </>
                      )}
                      <VerificationPlan checks={activeTask.plan.checks} />
                    </section>
                  )}
                {activeTask.error && (
                  <div className="task-error">
                    <AlertCircle size={16} />
                    <div>
                      <b>任务遇到问题</b>
                      <span>{activeTask.error}</span>
                    </div>
                    {activeTask.status === 'blocked' && (
                      <button
                        className="button secondary small-button"
                        onClick={() => void retryTask()}
                        disabled={taskBusy}
                      >
                        {taskBusy ? '正在重试…' : '重试任务'}
                      </button>
                    )}
                  </div>
                )}
                {(activeTask.status === 'blocked' ||
                  activeTask.status === 'ready') &&
                  activeTask.plan && (
                    <button
                      className="revise-plan-button"
                      onClick={() => void reviseTaskPlan()}
                      disabled={taskBusy}
                    >
                      <RefreshCw size={13} />
                      调整验证与执行方案
                    </button>
                  )}
                {(activeTask.status === 'running' ||
                  activeTask.status === 'publishing') && (
                  <div className="workflow-wait">
                    <LoaderCircle size={18} className="spin" />
                    <div>
                      <b>
                        {activeTask.status === 'running'
                          ? '正在执行并验证'
                          : '正在创建拉取请求'}
                      </b>
                      <span>状态会自动更新，断开连接时会自动轮询。</span>
                    </div>
                  </div>
                )}
                {(activeTask.history?.length > 0 || activeTask.diff) && (
                  <div className="review-area">
                    <div className="review-tabs">
                      <button
                        className={reviewTab === 'evidence' ? 'active' : ''}
                        onClick={() => setReviewTab('evidence')}
                      >
                        <ShieldCheck size={15} />
                        检查与审阅
                      </button>
                      <button
                        className={reviewTab === 'diff' ? 'active' : ''}
                        onClick={() => setReviewTab('diff')}
                      >
                        <Code2 size={15} />
                        代码差异
                      </button>
                    </div>
                    {reviewTab === 'evidence' ? (
                      <ReviewHistory rounds={activeTask.history ?? []} />
                    ) : (
                      <DiffView diff={activeTask.diff ?? ''} />
                    )}
                  </div>
                )}
                {(activeTask.status === 'ready' ||
                  activeTask.status === 'published') && (
                  <div className="publish-box">
                    <div>
                      <b>
                        {activeTask.status === 'published'
                          ? '草稿 PR 已创建'
                          : '确认草稿 PR 发布内容'}
                      </b>
                      <dl className="publish-details">
                        <div>
                          <dt>仓库</dt>
                          <dd>{activeTaskRepo?.url ?? '正在读取仓库信息'}</dd>
                        </div>
                        <div>
                          <dt>目标分支</dt>
                          <dd>{activeTaskRepo?.branch ?? '—'}</dd>
                        </div>
                        <div>
                          <dt>候选提交</dt>
                          <dd>{activeTask.candidate ?? '—'}</dd>
                        </div>
                      </dl>
                      {activeTask.publish_reconfirmation?.reason ===
                        'base_advanced' && (
                        <p className="publish-reconfirmation" role="status">
                          目标分支在上次确认后前移，当前候选已基于新基线复验通过（第{' '}
                          {activeTask.publish_reconfirmation.validated_round}
                          轮）。{activeTask.status === 'ready'
                            ? '请检查差异后再次确认创建草稿 PR。'
                            : '已确认并创建草稿 PR。'}
                        </p>
                      )}
                      {activeTask.status === 'ready' && (
                        <span>所有已配置的检查结果都保留在任务记录中。</span>
                      )}
                    </div>
                    {activeTask.status === 'ready' && <button
                      className="button primary"
                      onClick={() => void publishTask()}
                      disabled={taskBusy}
                    >
                      {taskBusy ? (
                        <LoaderCircle size={15} className="spin" />
                      ) : (
                        <>
                          <GitPullRequest size={15} />
                          创建草稿 PR
                        </>
                      )}
                    </button>}
                  </div>
                )}
                {activeTask.status === 'published' && activeTask.pr_url && (
                  <a
                    className="pr-link"
                    href={activeTask.pr_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <GitPullRequest size={17} />
                    <span>
                      <b>打开 GitHub 拉取请求</b>
                      <small>{activeTask.pr_url}</small>
                    </span>
                    <ExternalLink size={15} />
                  </a>
                )}
              </div>
            ) : (
              <div className="drawer-loading error-state">
                <AlertCircle size={18} />
                {actionError}
                <button
                  className="button secondary"
                  onClick={() => void loadTask(selectedTaskId)}
                >
                  重试
                </button>
              </div>
            )}
          </aside>
        </div>
      )}
    </div>
  )
}

function VerificationPlan({ checks }: { checks: Plan['checks'] }) {
  return (
    <div className="verification-plan">
      <div className="mini-label">
        <ShieldCheck size={13} />
        验证组合
      </div>
      {checks.map((check, index) => (
        <div className="planned-check-wrap" key={`${index}-${check.name}`}>
          <div className="planned-check">
            <span className="planned-check-icon">
              <Check size={12} />
            </span>
            <span className="planned-check-main">
              <b>{check.name}</b>
              <small>
                {check.profile} · {check.strategy}
              </small>
            </span>
            {check.command && <code>{check.command}</code>}
          </div>
          {check.setup_command && (
            <div className="planned-command">
              <span>准备</span>
              <code>{check.setup_command}</code>
            </div>
          )}
          {check.timeout_seconds && (
            <div className="planned-timeout">
              最长运行 {check.timeout_seconds} 秒
            </div>
          )}
          {!!check.baseline_files?.length && (
            <div className="planned-command">
              <span>基线验收文件</span>
              <code>{check.baseline_files.join('\n')}</code>
            </div>
          )}
          {check.environment && (
            <EnvironmentSummary environment={check.environment} />
          )}
        </div>
      ))}
    </div>
  )
}

function EnvironmentSummary({
  environment,
}: {
  environment: VerificationEnvironment
}) {
  const labels: string[] = []
  if (environment.python_version)
    labels.push(`Python ${environment.python_version}`)
  if (environment.node_version) labels.push(`Node ${environment.node_version}`)
  if (environment.browser) labels.push(environment.browser)
  if (environment.viewport)
    labels.push(environment.viewport === 'narrow' ? '窄屏' : '桌面')
  if (environment.database) labels.push(environment.database)
  Object.entries(environment.flags ?? {}).forEach(([key, value]) =>
    labels.push(`${key}=${value}`),
  )
  return labels.length ? (
    <div className="environment-labels">
      {labels.map((label) => (
        <span key={label}>{label}</span>
      ))}
    </div>
  ) : null
}

function ReviewHistory({ rounds }: { rounds: Round[] }) {
  if (rounds.length === 0)
    return (
      <div className="evidence-empty">
        <Clock3 size={18} />
        <span>执行后，这里会显示每轮检查结果与代码审阅。</span>
      </div>
    )
  return (
    <div className="round-list">
      {rounds.map((round) => (
        <article className="round-card" key={round.round}>
          <div className="round-header">
            <span className="round-index">第 {round.round} 轮</span>
            <span>{round.candidate}</span>
          </div>
          {round.summary && <p className="round-summary">{round.summary}</p>}
          {round.review?.findings?.length > 0 && (
            <div className="findings-list">
              <div className="mini-label">审阅发现</div>
              {round.review.findings.map((finding, index) => (
                <FindingRow
                  finding={finding}
                  key={`${index}-${finding.path}-${finding.line}`}
                />
              ))}
            </div>
          )}
          <div className="check-results">
            {round.checks.map((check, index) => (
              <CheckRow check={check} key={`${index}-${check.name}`} />
            ))}
          </div>
        </article>
      ))}
    </div>
  )
}

function FindingRow({ finding }: { finding: Finding }) {
  return (
    <div className="finding-row">
      <span className={`severity severity-${finding.severity.toLowerCase()}`}>
        {finding.severity}
      </span>
      <div>
        <b>
          {finding.path}:{finding.line}
        </b>
        <span>{finding.message}</span>
      </div>
    </div>
  )
}

const checkStatusLabels: Record<string, string> = {
  passed: '通过', failed: '失败', blocked: '阻塞', not_run: '未运行',
}

function CheckRow({ check }: { check: CheckType }) {
  const stages = check.verification
  return (
    <details className="check-row">
      <summary>
        <CheckMark status={check.status} />
        <span className="check-name">{check.name}</span>
        <span className="check-profile">
          {check.profile} · {check.strategy}
        </span>
        <span className={`check-status check-status-${check.status}`}>
          {checkStatusLabels[check.status] ?? check.status}
        </span>
      </summary>
      <div className="check-detail">
        {check.setup_command && <code>准备：{check.setup_command}</code>}
        {check.command && <code>{check.command}</code>}
        {check.timeout_seconds && (
          <span>最长运行 {check.timeout_seconds} 秒</span>
        )}
        {check.acceptance.length > 0 && (
          <span>覆盖验收条件：{check.acceptance.join('、')}</span>
        )}
        {check.environment && (
          <EnvironmentSummary environment={check.environment} />
        )}
        {stages ? (
          <>
            <span>总退出码 {check.exit_code ?? '未知'}</span>
            {([['候选检查', stages.candidate], ['基线复核', stages.baseline]] as const).map(
              ([label, stage]) => (
                <div className="check-stage" key={label}>
                  <b>{label}</b>
                  {stage ? (
                    <>
                      <span>{checkStatusLabels[stage.status] ?? stage.status} · 退出码 {stage.exit_code ?? '未知'}</span>
                      {label === '基线复核' && !!stages.restored_files.length && (
                        <span>恢复文件：{stages.restored_files.join('、')}</span>
                      )}
                      {stage.log && <pre>{stage.log}</pre>}
                    </>
                  ) : (
                    <span>{stages.candidate.status === 'passed' ? '无需复核' : '未运行'}</span>
                  )}
                </div>
              ),
            )}
          </>
        ) : (
          <>
            {check.exit_code != null && <span>历史记录退出码 {check.exit_code}</span>}
            {check.log && <pre>{check.log}</pre>}
          </>
        )}
        {check.artifacts?.map((artifact) => (
          <a
            className="artifact-link"
            href={artifact.url}
            target="_blank"
            rel="noreferrer"
            key={`${artifact.name}-${artifact.url}`}
          >
            <FileCode2 size={13} />
            {artifact.name}
            <ExternalLink size={12} />
          </a>
        ))}
      </div>
    </details>
  )
}

function DiffView({ diff }: { diff: string }) {
  return diff ? (
    <pre className="diff-view">
      {diff.split('\n').map((line, i) => (
        <span
          key={`${i}-${line}`}
          className={
            line.startsWith('+')
              ? 'diff-add'
              : line.startsWith('-')
                ? 'diff-remove'
                : ''
          }
        >
          {line || ' '}
        </span>
      ))}
    </pre>
  ) : (
    <div className="evidence-empty">
      <Code2 size={18} />
      <span>代码差异会在执行完成后显示。</span>
    </div>
  )
}
