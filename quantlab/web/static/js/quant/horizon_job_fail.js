/** Job 失败时识别 materialize_required，保留 error_code / hint 给 console。 */

/**
 * @param {object} opts
 * @param {object} opts.job 轮询到的 job
 * @param {string} opts.jobName
 * @param {string} [opts.label]
 * @param {(url: string) => Promise<{ok?: boolean, data?: any}>} opts.apiFetch
 * @param {"payload"|"result"} [opts.shape="payload"]
 *   - payload：直接返回失败体（/yhat-hl · /yhat-ht pollJob）
 *   - result：返回 job 形 `{ ...job, result }`（枢纽 awaitRidgeFitIfBackground）
 * @returns {Promise<object|null>} 非物化失败时 null，调用方再 throw
 */
export async function tryMaterializeFailFromJob({
  job,
  jobName,
  label = "拟合",
  apiFetch,
  shape = "payload",
}) {
  if (typeof apiFetch !== "function" || !jobName) return null;
  const fullFail = await apiFetch(`/api/jobs/${encodeURIComponent(jobName)}`);
  const gotFail = fullFail && fullFail.ok && fullFail.data && fullFail.data.job;
  const failJob = gotFail || job || {};
  const failRes = failJob.result;
  if (!failRes || typeof failRes !== "object") return null;
  const errText = String(failRes.error || failJob.error || "");
  const isMat =
    failRes.error_code === "materialize_required" || /请先物化/.test(errText);
  if (!isMat) return null;
  const payload = {
    ...failRes,
    success: false,
    error: failRes.error || failJob.error || `${label} 失败`,
    log_tail: String(failJob.log_tail || failRes.log_tail || ""),
  };
  if (shape === "result") {
    return { ...failJob, result: payload };
  }
  return payload;
}
