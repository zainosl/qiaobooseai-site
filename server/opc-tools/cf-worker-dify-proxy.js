// Optional Cloudflare Worker transparent relay for Dify Cloud API
// Deploy ONLY if Beijing ECS -> https://api.dify.ai/v1 shows latency/timeouts.
// After deploying, set DIFY_API_BASE=https://<your-worker>.workers.dev/v1 in OPC_TOOLS_ENV.

export default {
  async fetch(request) {
    const url = new URL(request.url);
    const target = "https://api.dify.ai" + url.pathname + url.search;
    const headers = new Headers(request.headers);
    headers.set("Host", "api.dify.ai");
    headers.delete("cf-connecting-ip");
    headers.delete("cf-ipcountry");
    headers.delete("cf-ray");
    headers.delete("cf-visitor");

    const resp = await fetch(target, {
      method: request.method,
      headers,
      body: request.method === "GET" || request.method === "HEAD" ? undefined : request.body,
      redirect: "follow",
    });

    return new Response(resp.body, {
      status: resp.status,
      statusText: resp.statusText,
      headers: resp.headers,
    });
  },
};
