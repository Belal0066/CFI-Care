"""Evaluation charts for the READMEs and reports. Run: python make_charts.py  (needs matplotlib)

Every number below is copied from a frozen report; the section is named next to it.
RAG: ai/docs/RAG_EVAL_REPORT_2026-12-16.md (R) and ai/docs/RAG_DECISIONS.md (D).
DOC2FHIR: ai/docs/EVAL_REPORT_2026-12-13.md (E).
"""
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm

HERE = os.path.dirname(os.path.abspath(__file__))
FAM = "Inter" if any("Inter" in f.name for f in fm.fontManager.ttflist) else "DejaVu Sans"
plt.rcParams.update({"font.family": FAM, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.spines.left": False, "axes.edgecolor": "#8a94a0", "xtick.color": "#5b6570",
                     "ytick.color": "#1f2933", "text.color": "#1f2933", "axes.labelcolor": "#5b6570"})
BASE, V2 = "#d98324", "#2f6f9f"          # orange = baseline / Tesseract, blue = rag-v2 / PaddleOCR-VL
GREY, LIGHT, RED = "#9aa4af", "#d9dee3", "#a8431a"
DPI = 170


def frame(title, sub, w=9.0, h=4.4):
    fig, ax = plt.subplots(figsize=(w, h), dpi=DPI)
    fig.subplots_adjust(left=0.27, right=0.96, top=0.80, bottom=0.14)
    fig.text(0.02, 0.945, title, fontsize=13, fontweight="bold", ha="left", va="center")
    fig.text(0.02, 0.885, sub, fontsize=9, color="#5b6570", ha="left", va="center")
    ax.xaxis.grid(True, color="#e6eaee", lw=0.8); ax.set_axisbelow(True); ax.tick_params(length=0)
    return fig, ax


def save(fig, name):
    fig.savefig(os.path.join(HERE, name), facecolor="white"); plt.close(fig); print("wrote", name)


def paired(ax, labels, a, b, alab, blab, fmt, xmax, la=None, lb=None):
    ys = range(len(labels)); h = 0.36
    ax.barh([y - h / 2 for y in ys], a, h, color=BASE, label=alab)
    ax.barh([y + h / 2 for y in ys], b, h, color=V2, label=blab)
    for y, v, t in zip(ys, a, la or [fmt(v) for v in a]): ax.text(v + xmax * 0.012, y - h / 2, t, va="center", fontsize=8.5)
    for y, v, t in zip(ys, b, lb or [fmt(v) for v in b]): ax.text(v + xmax * 0.012, y + h / 2, t, va="center", fontsize=8.5, fontweight="bold")
    ax.set_yticks(list(ys)); ax.set_yticklabels(labels, fontsize=9.5); ax.invert_yaxis(); ax.set_xlim(0, xmax)


# 1. What happened to the 200 questions (R section 1: 77/158 correct, 102/15 confident wrong, 114/34 any wrong, 9/8 declined)
def chart_outcomes():
    fig, ax = frame("What happened to the 200 unseen questions", "Same model for both systems, frozen automatic score. Declines count as wrong.", h=3.8)
    fig.subplots_adjust(left=0.17, top=0.78, bottom=0.30)
    rows = [("Baseline", [77, 114 - 102, 102, 9]), ("rag-v2", [158, 34 - 15, 15, 8])]
    cols = [(V2, "Correct"), (LIGHT, "Wrong, no value stated"), (RED, "Confident wrong"), (GREY, "Declined")]
    for i, (name, vals) in enumerate(rows):
        left = 0
        for v, (c, lab) in zip(vals, cols):
            ax.barh(i, v, 0.55, left=left, color=c, edgecolor="white", lw=1.5, label=lab if i == 0 else None)
            if v >= 8: ax.text(left + v / 2, i, str(v), ha="center", va="center", fontsize=9.5, color="white" if c in (V2, RED, GREY) else "#1f2933", fontweight="bold")
            left += v
    ax.set_yticks([0, 1]); ax.set_yticklabels([r[0] for r in rows], fontsize=10.5); ax.invert_yaxis(); ax.set_xlim(0, 200)
    ax.set_xlabel("questions", fontsize=9)
    ax.legend(ncol=4, loc="upper center", bbox_to_anchor=(0.5, -0.3), frameon=False, fontsize=9, handlelength=1.2)
    save(fig, "rag-outcomes.png")


# 2. Accuracy by question kind (R section 1; blog data rag.ts kinds)
def chart_kinds():
    fig, ax = frame("Correct answers by question kind", "Percent of questions in each kind answered correctly, frozen automatic score.", h=4.9)
    kinds = [("All questions (200)", 77, 158, 200), ("Latest or first value (108)", 23, 81, 108), ("Yes or no (55)", 42, 43, 55),
             ("Count (24)", 10, 21, 24), ("Other (10)", 2, 10, 10), ("List (3)", 0, 3, 3)]
    a = [100 * k / n for _, k, _, n in kinds]; b = [100 * k / n for _, _, k, n in kinds]
    paired(ax, [k[0] for k in kinds], a, b, "Baseline", "rag-v2", None, 118,
           [f"{k}/{n}  {100*k/n:.0f}%" for _, k, _, n in kinds], [f"{k}/{n}  {100*k/n:.0f}%" for _, _, k, n in kinds])
    ax.set_xticks([0, 25, 50, 75, 100]); ax.set_xticklabels(["0%", "25%", "50%", "75%", "100%"])
    ax.legend(ncol=2, loc="upper center", bbox_to_anchor=(0.45, -0.08), frameon=False, fontsize=9)
    save(fig, "rag-by-kind.png")


# 3. Development versus unseen test (R/D: dev 22,61,65,71 of 75; test 77 and 158 of 200)
def chart_dev_test():
    fig, ax = frame("Development scores rose to 95%; the unseen test gave 79%", "Development: 75 questions used to write the fixes. Test: 200 questions seen once, after the freeze.", w=9.2, h=4.4)
    fig.subplots_adjust(left=0.07, right=0.97, bottom=0.2)
    xs = [0, 1, 2, 3, 4.6, 5.6]
    vals = [100 * 22 / 75, 100 * 61 / 75, 100 * 65 / 75, 100 * 71 / 75, 38.5, 79.0]
    cols = [BASE, "#a9c4da", "#7aa3c4", "#4d86b0", BASE, V2]
    labs = ["Baseline\n(dev, 22/75)", "rag-v2\nfirst version\n(61/75)", "after first\nfixes\n(65/75)", "after second\nfixes\n(71/75)", "Baseline\n(test, 77/200)", "rag-v2\n(test, 158/200)"]
    ax.bar(xs, vals, 0.72, color=cols)
    for x, v in zip(xs, vals): ax.text(x, v + 1.8, f"{v:.0f}%" if x < 4 else f"{v:.1f}%", ha="center", fontsize=10, fontweight="bold")
    ax.set_xticks(xs); ax.set_xticklabels(labs, fontsize=8.5); ax.set_ylim(0, 112); ax.set_yticks([0, 25, 50, 75, 100]); ax.set_yticklabels(["0%", "25%", "50%", "75%", "100%"])
    ax.yaxis.grid(True, color="#e6eaee", lw=0.8); ax.xaxis.grid(False)
    ax.axvline(3.8, color="#c3cad1", lw=1, ls=(0, (4, 3)))
    ax.text(3.8, 104, "development  |  unseen test", ha="center", fontsize=8.5, color="#5b6570")
    ax.text(4.5, 62, "16 points below\ndevelopment", ha="center", fontsize=9, color=RED)
    save(fig, "rag-dev-vs-test.png")


# 4. The 42 remaining misses (R section 8)
def chart_misses():
    fig, ax = frame("Why rag-v2 still missed 42 of 200", "First thing that went wrong, labelled by hand from the saved steps. One cause per question.", h=3.9)
    fig.subplots_adjust(left=0.40)
    g = [("The benchmark reads the question another way", 11), ("Our own check blocked the right answer", 10), ("Looked in the wrong kind of record", 8),
         ("Asked the lookup for the wrong thing", 4), ("Found the records, gave the wrong answer", 4), ("Two records share the same time", 4), ("Right answer, scored wrong", 1)]
    ys = range(len(g)); ax.barh(list(ys), [v for _, v in g], 0.62, color=[LIGHT if i != 1 else BASE for i in ys])
    for y, (_, v) in zip(ys, g): ax.text(v + 0.25, y, str(v), va="center", fontsize=9.5, fontweight="bold")
    ax.set_yticks(list(ys)); ax.set_yticklabels([n for n, _ in g], fontsize=9.3); ax.invert_yaxis(); ax.set_xlim(0, 13)
    ax.set_xlabel("questions (the check that blocks right answers is highlighted)", fontsize=8.5)
    save(fig, "rag-misses.png")


# 5. Search study on 150 development questions (D section 1)
def chart_search():
    fig, ax = frame("Planned search beat the rerankers on 150 development questions", "Recall@5 and share of questions with every gold record in the top five. Neither reranker shipped.", h=4.3)
    fig.subplots_adjust(left=0.07, right=0.97, bottom=0.24)
    names = ["Baseline\nhybrid search", "Planned search,\nno reranker\n(shipped)", "Planned search\n+ MiniLM", "Planned search\n+ bge"]
    r5 = [0.431, 0.559, 0.454, 0.460]; allg = [0.393, 0.540, 0.433, 0.433]
    x = range(4); w = 0.36
    ax.bar([i - w / 2 for i in x], r5, w, color=[GREY, V2, GREY, GREY], label="Recall@5")
    ax.bar([i + w / 2 for i in x], allg, w, color=[LIGHT, "#7aa3c4", LIGHT, LIGHT], label="All gold records in top 5")
    for i, (a, b) in enumerate(zip(r5, allg)):
        ax.text(i - w / 2, a + 0.012, f"{a:.3f}", ha="center", fontsize=8.5, fontweight="bold" if i == 1 else None)
        ax.text(i + w / 2, b + 0.012, f"{b:.3f}", ha="center", fontsize=8.5)
    ax.set_xticks(list(x)); ax.set_xticklabels(names, fontsize=8.8); ax.set_ylim(0, 0.72)
    ax.yaxis.grid(True, color="#e6eaee", lw=0.8); ax.xaxis.grid(False)
    ax.text(2.5, 0.655, "17 questions better without a reranker, 1 worse\n(exact McNemar p = 0.00014, each reranker)", ha="center", fontsize=8.5, color="#5b6570")
    ax.legend(ncol=2, loc="upper left", frameon=False, fontsize=8.5)
    save(fig, "rag-search-study.png")


# 6. DOC2FHIR: where the 906 wrong, missing or extra value rows come from (E section 5.1)
def chart_error_causes():
    fig, ax = frame("Where DOC2FHIR's 906 wrong, missing or extra values come from", "One cause per row, 200 test images. Unit errors on rows with a correct value (417 rows) are counted separately.", h=4.6)
    fig.subplots_adjust(left=0.42)
    # value errors only: the three unit causes (311, 54, 52) are unit errors on rows whose value was right, outside the 906
    g = [("Earlier-date column read instead of the current one", 519), ("LLM skipped a row present in the OCR", 67),
         ("Censored value (< 0.5) emitted without a number", 57), ("OCR dropped the value", 57), ("Test name misread by OCR, so no LOINC", 55),
         ("Test name not mapped to LOINC", 53), ("OCR misread the value, LLM copied it", 38), ("Smaller causes", 906 - 846)]
    assert sum(v for _, v in g) == 906
    ys = range(len(g)); ax.barh(list(ys), [v for _, v in g], 0.62, color=[BASE] + [LIGHT] * (len(g) - 1))
    for y, (_, v) in zip(ys, g): ax.text(v + 6, y, str(v), va="center", fontsize=9, fontweight="bold" if y == 0 else None)
    ax.set_yticks(list(ys)); ax.set_yticklabels([n for n, _ in g], fontsize=8.8); ax.invert_yaxis(); ax.set_xlim(0, 590)
    ax.text(150, 2.5, "The 519-row cause is 57% of all value errors.\n145 of those rows reached delivery, in 6 documents.", va="center", fontsize=9, color="#5b6570")
    save(fig, "doc2fhir-error-causes.png")


# 7. DOC2FHIR: the review gate (E section 4.2)
def chart_gate():
    fig, ax = frame("What the review gate did with 200 documents", "Held means a person has to approve before delivery. A silent error is a wrong value delivered with no warning.", h=3.9)
    fig.subplots_adjust(left=0.05, top=0.78, bottom=0.34)
    parts = [(85, V2, "Delivered, correct"), (19, RED, "Delivered, wrong value (silent error)"), (46, BASE, "Held, had a real error"), (50, LIGHT, "Held, no error (false alarm)")]
    left = 0
    for v, c, lab in parts:
        ax.barh(0, v, 0.5, left=left, color=c, edgecolor="white", lw=1.5, label=lab)
        ax.text(left + v / 2, 0, str(v), ha="center", va="center", fontsize=11, fontweight="bold", color="#1f2933" if c == LIGHT else "white")
        left += v
    ax.set_xlim(0, 200); ax.set_ylim(-0.5, 0.5); ax.set_yticks([]); ax.set_xlabel("documents (100 scans and 100 phone photos)", fontsize=9)
    ax.legend(ncol=2, loc="upper center", bbox_to_anchor=(0.5, -0.3), frameon=False, fontsize=8.8, handlelength=1.2)
    save(fig, "doc2fhir-gate.png")


# 8. DOC2FHIR: printed words missing from the OCR text, by page region (E section 4.3)
def chart_ocr():
    fig, axes = plt.subplots(1, 2, figsize=(9.4, 4.3), dpi=DPI, sharey=True)
    fig.subplots_adjust(left=0.2, right=0.97, top=0.76, bottom=0.17, wspace=0.12)
    fig.text(0.02, 0.945, "Words missing from the OCR text, by region of the page", fontsize=13, fontweight="bold", ha="left", va="center")
    fig.text(0.02, 0.885, "Share of printed words absent from the OCR output. Lower is better. Result rows are what the extraction step needs.", fontsize=9, color="#5b6570", ha="left", va="center")
    regions = ["Header", "Result rows", "Other lines in the table", "Footer and notes"]
    data = {"Clean scans": ([12.6, 3.8, 35.4, 74.6], [2.5, 11.2, 4.2, 4.6]), "Phone photos": ([23.2, 8.5, 38.3, 75.5], [40.8, 56.9, 42.7, 50.4])}
    for ax, (title, (p, t)) in zip(axes, data.items()):
        ys = range(4); h = 0.36
        ax.axhspan(0.5, 1.5, color="#f3f6f9", zorder=0)
        ax.barh([y - h / 2 for y in ys], p, h, color=V2, label="PaddleOCR-VL"); ax.barh([y + h / 2 for y in ys], t, h, color=BASE, label="Tesseract (default settings)")
        for y, a, b in zip(ys, p, t):
            ax.text(a + 1.2, y - h / 2, f"{a:.1f}%", va="center", fontsize=8.3, fontweight="bold" if y == 1 else None); ax.text(b + 1.2, y + h / 2, f"{b:.1f}%", va="center", fontsize=8.3, fontweight="bold" if y == 1 else None)
        ax.set_title(title, fontsize=10, loc="left", color="#1f2933"); ax.set_xlim(0, 95); ax.set_xticks([0, 25, 50, 75]); ax.set_xticklabels(["0%", "25%", "50%", "75%"])
        ax.xaxis.grid(True, color="#e6eaee", lw=0.8); ax.set_axisbelow(True); ax.tick_params(length=0); ax.spines["left"].set_visible(False)
    axes[0].set_yticks(range(4)); axes[0].set_yticklabels(regions, fontsize=9.3); axes[0].invert_yaxis()
    h_, l_ = axes[0].get_legend_handles_labels(); fig.legend(h_, l_, ncol=2, loc="lower center", frameon=False, fontsize=9)
    save(fig, "doc2fhir-ocr-regions.png")


if __name__ == "__main__":
    for f in (chart_outcomes, chart_kinds, chart_dev_test, chart_misses, chart_search, chart_error_causes, chart_gate, chart_ocr):
        f()
