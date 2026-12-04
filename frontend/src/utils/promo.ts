export function formatMoney(cents: number) {
  return `¥${(Number(cents || 0) / 100).toFixed(2)}`;
}

export function buildServerOffsetMs(serverNow: string | null | undefined) {
  const serverTimestamp = Date.parse(serverNow || "");
  return Number.isNaN(serverTimestamp) ? 0 : serverTimestamp - Date.now();
}
