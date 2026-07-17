function ownerApiPort(rawPort: string | undefined): string {
  const port = Number(rawPort ?? "8000");
  return Number.isInteger(port) && port > 0 && port <= 65_535 ? String(port) : "8000";
}

export function ownerApiBaseUrl(): string {
  const configured = process.env.FACTORY_OWNER_BROWSER_API_URL
    ?? process.env.NEXT_PUBLIC_FACTORY_API_URL;
  return (
    configured ?? `http://127.0.0.1:${ownerApiPort(process.env.FACTORY_OWNER_API_PORT)}`
  ).replace(/\/$/u, "");
}
