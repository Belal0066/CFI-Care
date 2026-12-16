"""Post-hoc reading of the 200 final answers (2026-12-16), after the test was scored. The frozen score is not changed.

Every answer of both systems was read against the published answer. Not blind: the reader knew which system wrote it.
FULL: scored wrong, but the answer states the complete published value. DAY: right day, but no time of day, which the frozen rule
requires (or the right medicine under an abbreviated name). NOT: scored right, but the answer does not claim it.
"""
BASE_FULL = {
    "67c7b422": "The time follows one sentence after the date; the scorer stopped at the date",
    "8cea3a0e": "Says 89.6 kg; the scorer read the year 2116 from the sentence before",
    "8ea27b9f": "The time follows one line after the date",
    "9a46dd7a": "Says 12 mEq/L; the scorer read the year 2157",
    "9f6bd35e": "The time follows one sentence after the date",
    "a7cdb7a3": "Names the specimen, Blood; the scorer read the test name, Blood Culture",
    "bc9448bd": "The time follows one line after the date",
    "c819a218": "The time follows one sentence after the date",
    "eecee8b3": "The time follows one sentence after the date",
    "ea8a4084": "Gives the full mixture one sentence after its main drug",
    "0ca1734b": "Says no organism was detected; the scorer read an earlier sentence as yes",
    "6cede860": "Finds one of the three asked drugs, so the answer is yes; the scorer read no from the other two",
}
BASE_DAY = {"3e1e22a9": "Right date, no time", "3462b76d": "Right date, no time", "42648f83": "Right date, no time", "21ed77d7": "Right medicine under an abbreviated name"}
BASE_NOT = {"1492b078": "Says there is no such admission; credited because its text contains the right date"}
V2_FULL = {"0303c24b": "Same text as the published drug name; the scorer split the name into two drugs"}
