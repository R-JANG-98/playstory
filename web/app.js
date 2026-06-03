const STATUS = { pending: "대기", processing: "처리중", done: "완료", failed: "실패" };
let jobs = [];

const btn = document.getElementById("btn");
const msg = document.getElementById("msg");
const err = document.getElementById("err");
const rows = document.getElementById("rows");

function fmt(v) {
  if (!v) return "-";
  return new Date(v).toLocaleString("ko-KR", { timeZone: "Asia/Seoul" });
}

function render() {
  if (!jobs.length) {
    rows.innerHTML = "<tr><td colspan='6'>요청 없음</td></tr>";
    return;
  }
  rows.innerHTML = jobs
    .map(
      (j) => `<tr>
        <td>${j.id}</td>
        <td>${fmt(j.requested_at)}</td>
        <td>${fmt(j.started_at)}</td>
        <td>${fmt(j.completed_at)}</td>
        <td>${STATUS[j.status] || j.status}</td>
        <td>${j.file_path || "-"}${j.status === "done" && j.file_path ? ` <a href="/api/jobs/${j.id}/download">다운로드</a>` : ""}</td>
      </tr>`
    )
    .join("");
}

function upsert(job) {
  const i = jobs.findIndex((j) => j.id === job.id);
  if (i === -1) jobs.unshift(job);
  else jobs[i] = job;
  render();
}

async function init() {
  while (true) {
    const h = await fetch("/api/health").then((r) => r.json());
    if (h.ready) break;
    await new Promise((r) => setTimeout(r, 2000));
  }
  msg.hidden = true;
  btn.disabled = false;
  jobs = await fetch("/api/jobs").then((r) => r.json());
  render();

  const es = new EventSource("/api/jobs/events");
  es.addEventListener("job_update", (e) => upsert(JSON.parse(e.data)));
}

btn.onclick = async () => {
  err.hidden = true;
  const r = await fetch("/api/jobs/excel", { method: "POST" });
  if (!r.ok) {
    err.textContent = "요청 실패";
    err.hidden = false;
  }
};

init().catch((e) => {
  err.textContent = String(e);
  err.hidden = false;
});
