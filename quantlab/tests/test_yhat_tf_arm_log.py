"""T 臂每个 epoch 的 Holdout 行不能标成完成。"""

from __future__ import annotations

import os
import re
import subprocess
import unittest

from tests.conftest import ROOT

# 与 yhat_tf.js isEpochHoldoutLine 同一条。轮次 Holdout 带 rankIC=，不能当成结束行。
_EPOCH_HOLDOUT = re.compile(r"^transformer\s+ep=\d+/\d+\s+holdout\b")
_YHAT_TF_JS = os.path.join(ROOT, "web", "static", "js", "yhat_tf.js")


def _eval_live_arm(lines: list[str]) -> dict:
    """用 node 跑 liveArmFromLog（链式回归）。本机 node 较旧时去掉 ?. / ??。"""
    import json
    import tempfile

    with open(_YHAT_TF_JS, encoding="utf-8") as f:
        src = f.read()
    start = src.index("function numOrNull")
    end = src.index("function isChainFitJob")
    chunk = src[start:end]
    chunk = chunk.replace("export function liveArmFromLog", "function liveArmFromLog")
    # Node 11 不认 optional chaining / nullish；语义对这几处等价
    chunk = chunk.replace("pack?.mse ?? null", "(pack && pack.mse != null ? pack.mse : null)")
    chunk = chunk.replace("pack?.elapsed_sec ?? null", "(pack && pack.elapsed_sec != null ? pack.elapsed_sec : null)")
    payload = (
        chunk
        + "\nconst lines = "
        + json.dumps(lines, ensure_ascii=False)
        + ";\nconst out = liveArmFromLog(lines);\n"
        + "process.stdout.write(JSON.stringify(out));\n"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tmp:
        tmp.write(payload)
        path = tmp.name
    try:
        proc = subprocess.run(
            ["node", path],
            check=True,
            capture_output=True,
            text=True,
        )
    finally:
        os.unlink(path)
    return json.loads(proc.stdout)


class TestYhatTfArmLog(unittest.TestCase):
    def test_epoch_holdout_skipped_before_done(self):
        path = _YHAT_TF_JS
        with open(path, encoding="utf-8") as f:
            src = f.read()
        fn = src.split("export function liveArmFromLog", 1)[1].split(
            "export function armStatus", 1
        )[0]
        holdout_at = fn.find("if (isEpochHoldoutLine(s))")
        train_at = fn.find("if (isEpochTrainStatusLine(s))")
        fail_at = fn.find("if (/失败/.test(s))")
        rank_at = fn.find("s.match(/(?:^|\\s)rankIC=")
        ok_at = fn.find('phase = "ok"')
        self.assertGreater(holdout_at, 0)
        self.assertGreater(train_at, 0)
        self.assertLess(holdout_at, fail_at)
        self.assertLess(train_at, fail_at)
        self.assertLess(holdout_at, rank_at)
        self.assertLess(holdout_at, ok_at)
        self.assertIn("if (preview) pack = preview;", fn)
        self.assertIn("cs_ndcg_30: nums[4]", fn)
        self.assertNotIn("cs_ndcg_30: pack?.cs_ndcg_30 ?? null", fn)
        self.assertIn("isEpochTrainStatusLine", src)
        self.assertIn("isChainFinetuneStartLine", src)
        self.assertIn("预训练完成", src)
        self.assertIn("finetuneStarted", src)
        self.assertIn("valMSE", src)  # 注释提醒勿与 rankIC 混淆
        self.assertIn("bestMSE", src)
        self.assertIn("valNDCG30", src)
        self.assertIn("bestNDCG30", src)
        self.assertIn("大池预训练|沪深300微调", src)
        # 微调 ep 行要把预训练 ok 拉回 busy，不能只在 idle 时标 busy
        self.assertIn('if (phase !== "fail") phase = "busy";', fn)
        self.assertNotIn('if (phase === "idle") phase = "busy";', fn)
        hub = os.path.join(ROOT, "web", "static", "partials", "quant_panel.html")
        with open(hub, encoding="utf-8") as f:
            hub_html = f.read()
        self.assertEqual(hub_html.count(">NDCG@30<"), 2)
        self.assertEqual(hub_html.count(">命中<"), 4)
        self.assertIn(
            r"/^transformer\s+ep=\d+\/\d+\s+holdout\b/",
            src,
        )
        self.assertIn('setMetric(tag, "icir", fmtKpi3(pack?.cs_icir))', src)
        self.assertIn('setMetric(tag, "ndcg", fmtKpi3(pack?.cs_ndcg_30))', src)
        self.assertIn('setMetric(tag, "hit", fmtPct(pack?.sign_hit))', src)
        self.assertNotIn('setMetric(tag, "sign"', src)
        self.assertIn('setMetric(tag, "rankic", fmtKpi3(pack?.cs_rank_ic))', src)
        self.assertIn('setMetric(tag, "csicir", fmtKpi3(pack?.cs_icir))', src)
        hub_js = os.path.join(ROOT, "web", "static", "js", "quant", "hub_arm_t.js")
        with open(hub_js, encoding="utf-8") as f:
            hub_src = f.read()
        self.assertIn(
            '["命中", "排序分与实现收益同号。|排序分|<0.05 不计"]',
            hub_src,
        )
        self.assertIn("fmtHit(pack?.sign_hit)", hub_src)
        self.assertNotIn("fmtIc(pack?.cs_rank_icir)", src)
        panel = os.path.join(ROOT, "web", "static", "partials", "yhat_factory_panel.html")
        with open(panel, encoding="utf-8") as f:
            html = f.read()
        self.assertIn(">Rank IC<", html)
        self.assertIn(">Top10% y<", html)
        self.assertNotIn(">RankIC<", html)
        self.assertEqual(html.count("yhat-tf-arm-metrics--five"), 12)
        self.assertEqual(html.count('data-arm-metric="L:ndcg"'), 2)
        self.assertEqual(html.count('data-arm-metric="L:hit"'), 4)
        self.assertNotIn('data-arm-metric="L:sign"', html)
        self.assertEqual(html.count(">MSE<"), 6)
        self.assertNotIn(">斜率<", html)
        self.assertNotIn(">正侧实现<", html)
        self.assertEqual(hub_html.count(">MSE<"), 2)
        self.assertNotIn(">斜率<", hub_html)
        self.assertIn('setMetric(tag, "mse", fmtKpi3(pack?.mse))', src)
        self.assertEqual(html.count('data-arm-metric="T:rankic"'), 2)
        self.assertEqual(html.count('data-arm-metric="T:csicir"'), 2)
        self.assertNotIn(">TopY<", html)
        self.assertIn("function rawLogLines(raw)", src)
        self.assertIn('tag === "T"\n        ? rawLogLines(st?.log_tail)', src)
        self.assertEqual(hub_html.count("data-fit-curves"), 9)
        self.assertEqual(html.count("data-fit-curves"), 4)
        self.assertIn("paintFitCurves(root, st?.fit_curve)", src)
        fit_js = os.path.join(ROOT, "web", "static", "js", "fit_curves.js")
        with open(fit_js, encoding="utf-8") as f:
            fit_src = f.read()
        self.assertIn("curve?.best_ep", fit_src)
        self.assertIn(
            'const label = mark.stage === "pre" || mark.stage === "ft" ? mark.stage : "best";',
            fit_src,
        )
        self.assertIn("ctx.fillText(label, x, L.padT + 2);", fit_src)

    def test_epoch_holdout_lines_are_not_terminal(self):
        current = (
            "transformer ep=4/6 holdout rankIC=0.0781 ICIR=0.4629 "
            "rankICIR=0.2100 sign_hit=0.5386 topY=-0.0128 n=95629"
        )
        current_fail = "transformer ep=3/6 holdout 失败：RuntimeError: boom"
        self.assertIsNotNone(_EPOCH_HOLDOUT.match(current))
        self.assertIsNotNone(_EPOCH_HOLDOUT.match(current_fail))
        for line in (
            "transformer step=22021 ep=5/6 [4041/4495] loss=1.3766",
            "transformer ep=4/6 done train_loss=1.4498 val_loss=1.2 valMSE=1.1 bestMSE=1.05",
            "transformer ep=4/6 done train_loss=1.4498 val_loss=1.2 valNDCG30=0.42 bestNDCG30=0.45",
            "transformer ep=4/6 val 失败：RuntimeError: boom",
            "transformer early stop at ep=4 step=100 best_epoch=2 best_valMSE=1.05",
            "transformer early stop at ep=4 step=100 best_epoch=2 best_valNDCG30=0.45",
            "ArmL rankIC=0.0378 ICIR=0.2271 sign_hit=0.5046 topY=-0.0448 740.94s",
            "ArmT seed=42 rankIC=0.0362 ICIR=0.2292 sign_hit=0.5319 topY=0.1935 2509.98s",
            "ArmT 失败：MaterializeRequired: cube miss",
            "T_transformer   0.036    0.210    0.229    0.532    0.650    0.194",
        ):
            self.assertIsNone(_EPOCH_HOLDOUT.match(line), msg=line)

    def test_chain_finetune_does_not_stick_on_pretrain_done(self):
        pretrain_done = (
            "ArmT seed=42 rankIC=0.0362 ICIR=0.2292 "
            "sign_hit=0.5319 topY=0.1935 2509.98s"
        )
        after_pretrain = _eval_live_arm(
            [
                "transformer fit start",
                "transformer ep=1/6 done train_loss=1.4 val_loss=1.2",
                pretrain_done,
            ]
        )
        self.assertEqual(after_pretrain["phase"], "ok")
        self.assertFalse(after_pretrain["finetuneStarted"])

        during_finetune = _eval_live_arm(
            [
                "==== 大池预训练 ====",
                "transformer fit start",
                pretrain_done,
                "==== 沪深300微调 ====",
                "ArmT finetune from oo-20261126-pre",
                "transformer init=pretrain",
                "transformer fit start",
                "transformer ep=1/6 done train_loss=1.1 val_loss=1.0",
                "transformer ep=1/6 holdout rankIC=0.04 ICIR=0.2 "
                "sign_hit=0.51 topY=0.01 n=100",
            ]
        )
        self.assertEqual(during_finetune["phase"], "busy")
        self.assertTrue(during_finetune["finetuneStarted"])
        self.assertIsNotNone(during_finetune["pack"])

        finetune_done = _eval_live_arm(
            [
                pretrain_done,
                "==== 沪深300微调 ====",
                "ArmT finetune from oo-20261126-pre",
                "transformer ep=2/6 done train_loss=1.0 val_loss=0.9",
                "ArmT seed=42 rankIC=0.0410 ICIR=0.2400 "
                "sign_hit=0.5400 topY=0.2100 800.00s",
            ]
        )
        self.assertEqual(finetune_done["phase"], "ok")
        self.assertTrue(finetune_done["finetuneStarted"])
        self.assertAlmostEqual(finetune_done["pack"]["cs_rank_ic"], 0.041)


if __name__ == "__main__":
    unittest.main()
