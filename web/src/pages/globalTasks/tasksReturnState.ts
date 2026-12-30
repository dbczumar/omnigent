/**
 * How the Tasks list looked when a task was opened from it, kept per history entry, so Back
 * returns to the same place. A new visit to Tasks is a new entry and starts from the defaults.
 */
export interface TasksReturnState {
  doneOpen: boolean;
  openedId: string;
}

const MAX_KEPT = 50;
const returnStates = new Map<string, TasksReturnState>();

export function rememberTasksReturn(entryKey: string, state: TasksReturnState): void {
  returnStates.delete(entryKey);
  returnStates.set(entryKey, state);
  if (returnStates.size > MAX_KEPT) {
    const oldest = returnStates.keys().next().value;
    if (oldest !== undefined) returnStates.delete(oldest);
  }
}

export function tasksReturnFor(entryKey: string): TasksReturnState | undefined {
  return returnStates.get(entryKey);
}
