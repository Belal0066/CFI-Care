"""Why each of the 42 final questions rag-v2 did not get right went wrong. Read by hand on 2026-12-16 from the saved steps, then
checked against the patient tables. One label per question: the first step that went wrong."""
GROUPS = {
    "blocked": "Our own check blocked the right answer",
    "reading": "The benchmark reads the question another way",
    "kind": "Looked in the wrong kind of record",
    "lookup": "Asked the lookup for the wrong thing",
    "final": "Found the records, gave the wrong answer",
    "tie": "Two records share the same time",
    "scorer": "Right answer, scored wrong",
}
FIELD = "It found the right record and proposed its time. The check misread the question as asking for a value or a name, and refused."
SEARCH = "Search found the exact procedure and it proposed yes. The check accepts a yes only from a direct lookup, and it never made one."
NOREC = "The right answer was no, and it proposed no. The check refused because no record had that name, so it gave up."
GROWTH = "The record holds culture results that say nothing grew. The benchmark counts a result only when an organism was found."
MISSES = {
    "0c85c0a3": ("blocked", FIELD + " It then gave the volume, 80 ml."), "7c0902c0": ("blocked", FIELD + " It then gave the procedure's name."),
    "844423be": ("blocked", FIELD + " It then repeated the diagnosis."), "bc9448bd": ("blocked", FIELD + " It then gave the volume, 200 ml."),
    "3e1e22a9": ("blocked", "It found the right organism record and its date. The check expected a lab record because the question says laboratory test, and refused."),
    "2f095ecc": ("blocked", NOREC), "48ff9e15": ("blocked", NOREC),
    "4d068916": ("blocked", SEARCH), "6af6af9c": ("blocked", SEARCH), "fe5785d2": ("blocked", SEARCH),
    "0958e7b8": ("reading", GROWTH), "0e7d7a74": ("reading", GROWTH), "a7dab0e9": ("reading", GROWTH), "e6d78504": ("reading", GROWTH),
    "03447916": ("reading", "It gave the earliest procedure by date, the emergency triage. The published query sorts by a start time that some procedures do not have."),
    "184e8fc7": ("reading", "It gave the latest procedure by date, 20 December. The published answer is from 10 December: its query sorts by a start time that some procedures do not have."),
    "ebf4ae02": ("reading", "It gave the latest procedure by date, 1 August. The published query sorts by a start time that this procedure does not have."),
    "1fe3baa7": ("reading", "It took the last procedure of 29 February. The published query stops at 07:45 that morning, a time the question does not state."),
    "21ed77d7": ("reading", "Asked what was last given, it looked at doses given. The published answer looks at prescriptions."),
    "92d0c9d5": ("reading", "Asked for drugs administered, it counted drugs given: 16. The published answer counts drugs prescribed: 23."),
    "07a2cc31": ("kind", "The question is about a prescription. It looked at doses given instead."),
    "30122ec6": ("kind", "The dose is on the prescription. It looked at doses given, found no amount and gave up."),
    "30609355": ("kind", "The first test was a microbiology screen. It looked only at chemistry and blood tests."),
    "fb00e3a9": ("kind", "The first test was a blood culture. It looked only at chemistry and blood tests."),
    "4513e5d9": ("kind", "The last intake was a medication dose at 18:26. It looked only at ICU infusions and found 15:30."),
    "8e0652fa": ("kind", "The last intake was a medication dose on 2 February. It looked only at ICU infusions."),
    "89557434": ("kind", "It gave the ICU stay's unit. The hospital stay, which started 42 minutes later, lists Cardiac Surgery."),
    "9f6bd35e": ("kind", "Pericardial is an output. It searched the bedside chart and settled for a drain with a similar name."),
    "1a33390b": ("lookup", "It put the test's name, Base Excess, in the box for the specimen, so nothing matched."),
    "3644c53f": ("lookup", "It searched the admission type for PHYSICIAN REFERRAL. That value is stored as the admission source."),
    "c819a218": ("lookup", "IH is a route, inhalation. It searched for a drug called IH."),
    "e486c406": ("lookup", "It did not look for Pre-Admission. It counted Foley and other outputs instead."),
    "020a0aa7": ("final", "The highest value it found was 1, which is not above 50. It still said yes."),
    "b6b611f3": ("final", "Every record it found says Stage IV, a severe ulcer. It still said the levels were normal."),
    "7e63948b": ("final", "It found the right stay, but answered how the patient left instead of when."),
    "a7f9d361": ("final", "Two products with the same name were counted as one: 24 instead of 25."),
    "b5ffcc33": ("reading", "It took the last stay of 2136, which began on 31 December at 21:40. The published query stops at 02:23 that morning, a time the question does not state."),
    "6ac0224d": ("tie", "Creatinine and the answer it gave come from the same sample at the same minute. The benchmark accepts one."),
    "99d4ce21": ("tie", "Several results share the first minute. The benchmark accepts one."),
    "ade74d4e": ("tie", "Two outputs were recorded at 16:00. The benchmark accepts the other one."),
    "f8314c78": ("tie", "A blood test and the screen it named share the same minute. The benchmark accepts the blood test."),
    "0303c24b": ("scorer", "The answer is the published drug name, word for word. The scorer split the name into two drugs."),
}
assert len(MISSES) == 42
