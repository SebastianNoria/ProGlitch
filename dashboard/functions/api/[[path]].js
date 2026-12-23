// Cloudflare Pages Function: /api/* -> reads directly from Cloudflare D1 binding (env.DB)
// Deploy dashboard/ to Cloudflare Pages and bind your D1 database as "DB".

export async function onRequest(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const path = url.pathname.replace(/^\/api\/?/, "").replace(/\/$/, "");

  const headers = {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
  };

  if (!env.DB) {
    return new Response(
      JSON.stringify({ error: "Cloudflare D1 binding 'DB' no configurado en Cloudflare Pages." }),
      { status: 500, headers }
    );
  }

  try {
    if (path === "summary") {
      const tables = ["products", "price_history", "anomalies", "store_health", "flight_deals"];
      const counts = {};
      for (const t of tables) {
        const res = await env.DB.prepare(`SELECT COUNT(1) AS cnt FROM ${t}`).first();
        counts[t] = res ? res.cnt : 0;
      }
      return new Response(JSON.stringify({ counts }), { headers });
    }

    if (path === "anomalies") {
      const { results } = await env.DB.prepare(
        "SELECT * FROM anomalies ORDER BY detected_at DESC, id DESC LIMIT 100"
      ).all();
      return new Response(JSON.stringify({ items: results || [] }), { headers });
    }

    if (path === "health") {
      const { results } = await env.DB.prepare(
        `SELECT sh.* FROM store_health sh
         INNER JOIN (SELECT store, MAX(id) AS max_id FROM store_health GROUP BY store) latest
         ON sh.id = latest.max_id
         ORDER BY sh.platform, sh.store`
      ).all();
      return new Response(JSON.stringify({ items: results || [] }), { headers });
    }

    if (path === "flights") {
      const { results } = await env.DB.prepare(
        "SELECT * FROM flight_deals ORDER BY scraped_at DESC, id DESC LIMIT 100"
      ).all();
      return new Response(JSON.stringify({ items: results || [] }), { headers });
    }

    if (path === "products") {
      const { results } = await env.DB.prepare(
        "SELECT * FROM products WHERE in_stock = 1 ORDER BY current_price DESC LIMIT 60"
      ).all();
      return new Response(JSON.stringify({ items: results || [] }), { headers });
    }

    return new Response(JSON.stringify({ error: "Not found" }), { status: 404, headers });
  } catch (err) {
    return new Response(JSON.stringify({ error: String(err) }), { status: 500, headers });
  }
}
