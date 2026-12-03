import { loadUser } from "./api";

export async function App() {
  return fetch("/api/users");
}

export function taskDetail(taskId: string) {
  return api(`/tasks/${taskId}`);
}

export function listDjangoUsers() {
  return fetch("/api/v2/users/");
}
