// Next can reframe a validated response as chunked and remove Content-Length.
// Only the proxy writes this value, after checking the API's exact length.
export const verifiedVideoLength = "X-AI4IA-Video-Bytes";

export async function privateVideoBytes(response: Response, source: "api" | "proxy") {
  const headers = response.headers;
  const declared = headers.get("Content-Length");
  const length = (source === "api" ? declared : headers.get(verifiedVideoLength)) ?? "";
  const size = Number(length);
  const cache = headers.get("Cache-Control")?.toLowerCase().split(",").map((part) => part.trim());
  if (response.status !== 200 || response.redirected || !response.body ||
    headers.get("Content-Type") !== "video/mp4" || !cache?.includes("no-store") || cache.includes("public") ||
    ["Content-Encoding", "Content-Range", "Location", "Link"].some((key) => headers.has(key)) ||
    (declared !== null && (declared !== length || headers.has("Transfer-Encoding"))) ||
    !/^[1-9]\d{0,7}$/.test(length) || size > 32 * 1024 * 1024) {
    await response.body?.cancel();
    throw new Error("Video content unavailable");
  }
  const reader = response.body.getReader();
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (offset + value.byteLength > size) {
      await reader.cancel();
      throw new Error("Invalid video size");
    }
    bytes.set(value, offset);
    offset += value.byteLength;
  }
  if (offset !== size) throw new Error("Incomplete video");
  return bytes;
}
