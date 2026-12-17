"use strict";
// All data is written with textContent: repository data is untrusted.

const $ = (id) => document.getElementById(id);
const form = $("query");
let current = null; // the query behind the results on screen

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function fmt(value, suffix = "") {
  return value === null || value === undefined ? "—" : `${value}${suffix}`;
}

function pct(value) {
  return value === null || value === undefined ? "—" : `${Math.round(value * 100)}%`;
}

function setStatus(text, isError = false) {
  $("status").textContent = text;
  $("status").className = isError ? "error" : "";
}

function buildQuery() {
  const data = new FormData(form);
  const [owner, repo] = String(data.get("repo")).trim().split("/");
  const params = new URLSearchParams();
  for (const key of ["since", "until"]) if (data.get(key)) params.set(key, data.get(key));
  if (data.get("include_bots")) params.set("include_bots", "true");
  return { path: `/api/v1/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/review-insights`, params };
}

async function getJson(url) {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

function row(cells) {
  const tr = el("tr");
  cells.forEach(([text, cls]) => tr.appendChild(el("td", text, cls)));
  return tr;
}

function render(data) {
  const s = data.summary;
  const tiles = [
    [s.prs_opened, "PRs opened"],
    [s.reviews_submitted, "Reviews submitted"],
    [fmt(s.median_hours_to_first_review, " h"), "Median wait for first review"],
    [fmt(s.p90_hours_to_first_review, " h"), "90th percentile wait"],
    [pct(s.top_reviewer_share), "Reviews by the busiest reviewer"],
    [fmt(s.reviewers_covering_half), "Reviewers doing half the reviews"],
    [`${s.prs_merged_without_review} of ${s.prs_merged}`, "Merged without review"],
    [s.prs_awaiting_first_review, "Open PRs still waiting"],
  ];
  $("tiles").replaceChildren(...tiles.map(([value, label]) => {
    const tile = el("div", null, "tile");
    tile.append(el("div", value, "value"), el("div", label, "label"));
    return tile;
  }));

  $("reviewers").replaceChildren(...data.reviewers.map((r) => row([
    [r.login], [r.reviews, "num"], [pct(r.share_of_reviews), "num"], [r.approvals, "num"],
    [r.changes_requested, "num"], [r.prs_reviewed, "num"], [r.first_responses, "num"],
  ])));
  $("weekly").replaceChildren(...data.weekly.map((w) => row([
    [w.week_start], [w.prs_opened, "num"], [w.reviews_submitted, "num"], [fmt(w.median_hours_to_first_review), "num"],
  ])));

  const q = data.data_quality;
  const notes = [`${q.prs_considered} PRs analysed`, `synced ${new Date(q.synced_at).toLocaleString()}`];
  if (q.bot_prs_excluded) notes.push(`${q.bot_prs_excluded} bot-authored PRs excluded`);
  if (q.bot_reviews_excluded) notes.push(`${q.bot_reviews_excluded} bot reviews excluded`);
  if (q.prs_with_truncated_reviews) notes.push(`${q.prs_with_truncated_reviews} PRs had over 100 reviews (first 100 counted)`);
  $("quality").textContent = [...notes, ...q.warnings].join(" · ");
  $("narrative").replaceChildren();
  $("results").hidden = false;
}

const IMPORTANCE = {
  high: { icon: "🔴", label: "High" },
  medium: { icon: "🟠", label: "Medium" },
  low: { icon: "🟡", label: "Low" },
};

function renderNarrative(data) {
  const box = $("narrative");
  box.replaceChildren();
  const legend = el("p", "🔴 High   🟠 Medium   🟡 Low importance · click a finding for detail", "muted");
  box.appendChild(legend);
  const rank = { high: 0, medium: 1, low: 2 };
  const sorted = [...data.findings].sort(
    (a, b) => (rank[a.importance] ?? 1) - (rank[b.importance] ?? 1)
  );
  for (const f of sorted) {
    const card = el("details", null, f.supported ? "finding" : "finding unsupported");
    const level = IMPORTANCE[f.importance] || IMPORTANCE.medium;
    const summary = el("summary", null);
    const icon = el("span", level.icon, "icon");
    icon.title = `${level.label} importance`;
    icon.setAttribute("aria-label", `${level.label} importance`);
    summary.append(icon, el("span", f.title, "title"));
    card.append(
      summary,
      el("p", f.observation),
      el("p", `Hypothesis: ${f.hypothesis.replace(/^\s*hypothesis:\s*/i, "")}`),
      el("div", `Confidence ${Math.round(f.confidence * 100)}% (model said ${Math.round(f.model_confidence * 100)}%)`, "confidence"),
    );
    const list = el("ul", null, "evidence");
    for (const e of f.evidence) {
      const item = el("li", `${e.verified ? "✓" : "✗"} ${e.path} = ${e.claimed} — ${e.note}`, e.verified ? "ok" : "bad");
      list.appendChild(item);
    }
    card.appendChild(list);
    box.appendChild(card);
  }
  const v = data.verification;
  box.appendChild(el("p", `${v.evidence_verified} of ${v.evidence_items} evidence numbers matched the data · ${data.model}${data.cached ? " · cached" : ""}`, "muted"));
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  setStatus("Fetching from GitHub…");
  try {
    current = buildQuery();
    render(await getJson(`${current.path}?${current.params}`));
    setStatus("");
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    button.disabled = false;
  }
});

$("explain").addEventListener("click", async () => {
  if (!current) return;
  const button = $("explain");
  button.disabled = true;
  setStatus("Asking the model…");
  try {
    renderNarrative(await getJson(`${current.path}/narrative?${current.params}`));
    setStatus("");
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    button.disabled = false;
  }
});
