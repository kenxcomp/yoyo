export function safeLink() {
  return '';
}

export function start() {
  return {refresh: async () => {}, ready: Promise.resolve()};
}
