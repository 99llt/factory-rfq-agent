export const backendCapabilities = {
  health: "ready",
  getInquiry: "ready",
  inquiryCommands: "ready",
  uploadInquiryAttachment: "ready",
  listInquiries: "planned",
  listWorkItems: "planned",
  knowledgeDocuments: "planned",
  factoryCatalog: "planned",
} as const;

const apiBase = (process.env.NEXT_PUBLIC_FACTORY_API_BASE_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");

export class FactoryApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export async function fetchInquiry(inquiryId: string, bearerToken: string): Promise<unknown> {
  const response = await fetch(`${apiBase}/api/v1/inquiries/${encodeURIComponent(inquiryId)}`, {
    headers: { Authorization: `Bearer ${bearerToken}` },
    cache: "no-store",
  });
  if (!response.ok) throw new FactoryApiError("读取询单失败", response.status);
  return response.json();
}

export async function checkBackendHealth(): Promise<boolean> {
  try {
    const response = await fetch(`${apiBase}/health`, { cache: "no-store" });
    return response.ok;
  } catch {
    return false;
  }
}
