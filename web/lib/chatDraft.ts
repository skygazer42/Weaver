// One per chat. Only the composer subscribes, and its draft survives a visit to the library.
export function createChatDraft() {
  let value = ''
  const listeners = new Set<() => void>()
  return {
    get: () => value,
    set(next: string | ((previous: string) => string)) {
      const text = typeof next === 'function' ? next(value) : next
      if (text === value) return
      value = text
      listeners.forEach(notify => notify())
    },
    subscribe(notify: () => void) {
      listeners.add(notify)
      return () => { listeners.delete(notify) }
    },
  }
}
