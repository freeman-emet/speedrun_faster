/**
 * Cloudflare Email Worker for ODAB Speedrun
 *
 * Receives inbound email on a catch-all domain, extracts the local part
 * (user ID), stores the raw message in R2, and indexes metadata in KV
 * for fast polling by the agent's email client.
 *
 * Also exposes an HTTP API for the agent to list/read/delete emails.
 */

export interface Env {
  EMAIL_STORE: R2Bucket;
  EMAIL_INDEX: KVNamespace;
  ALLOWED_DOMAIN: string;
  API_SECRET: string;
}

interface EmailMeta {
  id: string;
  userId: string;
  from: string;
  to: string;
  subject: string;
  receivedAt: string;
  r2Key: string;
}

function extractUserId(toAddress: string, domain: string): string | null {
  const match = toAddress.match(new RegExp(`^([^@]+)@${domain.replace(".", "\\.")}$`, "i"));
  return match ? match[1] : null;
}

async function handleEmail(message: ForwardableEmailMessage, env: Env): Promise<void> {
  const toAddr = message.to;
  const userId = extractUserId(toAddr, env.ALLOWED_DOMAIN);

  if (!userId) {
    message.setReject(`Unknown recipient: ${toAddr}`);
    return;
  }

  const id = crypto.randomUUID();
  const receivedAt = new Date().toISOString();
  const r2Key = `emails/${userId}/${receivedAt.slice(0, 10)}/${id}.eml`;

  const rawEmail = await new Response(message.raw).arrayBuffer();
  await env.EMAIL_STORE.put(r2Key, rawEmail, {
    customMetadata: {
      from: message.from,
      to: toAddr,
      subject: message.headers.get("subject") || "(no subject)",
      userId,
      receivedAt,
    },
  });

  const meta: EmailMeta = {
    id,
    userId,
    from: message.from,
    to: toAddr,
    subject: message.headers.get("subject") || "(no subject)",
    receivedAt,
    r2Key,
  };

  const indexKey = `user:${userId}:${id}`;
  await env.EMAIL_INDEX.put(indexKey, JSON.stringify(meta), {
    expirationTtl: 60 * 60 * 24 * 30,
  });
}

function authenticate(request: Request, env: Env): boolean {
  const auth = request.headers.get("Authorization");
  if (!auth) return false;
  const token = auth.replace(/^Bearer\s+/i, "");
  return token === env.API_SECRET;
}

async function handleHttpRequest(request: Request, env: Env): Promise<Response> {
  if (!authenticate(request, env)) {
    return new Response(JSON.stringify({ error: "Unauthorized" }), {
      status: 401,
      headers: { "Content-Type": "application/json" },
    });
  }

  const url = new URL(request.url);
  const path = url.pathname;

  // GET /api/emails?userId=xxx&since=ISO&limit=50
  if (request.method === "GET" && path === "/api/emails") {
    const userId = url.searchParams.get("userId");
    if (!userId) {
      return jsonResponse({ error: "userId required" }, 400);
    }

    const since = url.searchParams.get("since") || "1970-01-01T00:00:00Z";
    const limit = parseInt(url.searchParams.get("limit") || "50", 10);

    const prefix = `user:${userId}:`;
    const list = await env.EMAIL_INDEX.list({ prefix, limit: 1000 });

    const emails: EmailMeta[] = [];
    for (const key of list.keys) {
      const raw = await env.EMAIL_INDEX.get(key.name);
      if (!raw) continue;
      const meta: EmailMeta = JSON.parse(raw);
      if (meta.receivedAt >= since) {
        emails.push(meta);
      }
      if (emails.length >= limit) break;
    }

    emails.sort((a, b) => a.receivedAt.localeCompare(b.receivedAt));
    return jsonResponse({ emails, count: emails.length });
  }

  // GET /api/emails/:id?userId=xxx  -- fetch raw .eml
  if (request.method === "GET" && path.startsWith("/api/emails/")) {
    const id = path.split("/").pop();
    const userId = url.searchParams.get("userId");
    if (!id || !userId) {
      return jsonResponse({ error: "id and userId required" }, 400);
    }

    const indexKey = `user:${userId}:${id}`;
    const raw = await env.EMAIL_INDEX.get(indexKey);
    if (!raw) {
      return jsonResponse({ error: "Email not found" }, 404);
    }

    const meta: EmailMeta = JSON.parse(raw);
    const obj = await env.EMAIL_STORE.get(meta.r2Key);
    if (!obj) {
      return jsonResponse({ error: "Email body not found in storage" }, 404);
    }

    const body = await obj.text();
    return jsonResponse({ meta, body });
  }

  // DELETE /api/emails/:id?userId=xxx
  if (request.method === "DELETE" && path.startsWith("/api/emails/")) {
    const id = path.split("/").pop();
    const userId = url.searchParams.get("userId");
    if (!id || !userId) {
      return jsonResponse({ error: "id and userId required" }, 400);
    }

    const indexKey = `user:${userId}:${id}`;
    const raw = await env.EMAIL_INDEX.get(indexKey);
    if (raw) {
      const meta: EmailMeta = JSON.parse(raw);
      await env.EMAIL_STORE.delete(meta.r2Key);
      await env.EMAIL_INDEX.delete(indexKey);
    }

    return jsonResponse({ deleted: true });
  }

  return jsonResponse({ error: "Not found" }, 404);
}

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data, null, 2), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export default {
  async email(message: ForwardableEmailMessage, env: Env): Promise<void> {
    await handleEmail(message, env);
  },

  async fetch(request: Request, env: Env): Promise<Response> {
    return handleHttpRequest(request, env);
  },
};
