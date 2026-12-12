"""Printed analyte name (+ unit) -> LOINC code, for the lab reports DOC2FHIR reads.

Written from LOINC's own definitions and common clinical usage, NOT from the eval
gold: copying the eval set's printed names would make the test score measure how
well the table memorised one generator's wording. The eval dev set is used only to
measure this table.

Names are matched after normalisation (case, accents, punctuation and word order
ignored, so "IRON, TOTAL" == "Total iron"). Where LOINC has separate codes for the
same analyte, the unit (or a word in the name) chooses:
  - white-cell differential: percent ("%") vs absolute count;
  - mass vs molar concentration (mg/dL vs mmol/L or umol/L).
A name that is not in the table, or a differential row whose kind cannot be told,
gets no code: a missing code is better than a wrong one.
"""
from __future__ import annotations

import re
import unicodedata

# analyte key -> codes. "mass"/"molar" or "pct"/"abs" pick by unit; "any" is unit-free.
CODES: dict[str, dict[str, tuple[str, str]]] = {
    # haematology
    "wbc": {"any": ("6690-2", "Leukocytes [#/volume] in Blood by Automated count")},
    "rbc": {"any": ("789-8", "Erythrocytes [#/volume] in Blood by Automated count")},
    "hgb": {"any": ("718-7", "Hemoglobin [Mass/volume] in Blood")},
    "hct": {"any": ("4544-3", "Hematocrit [Volume Fraction] of Blood by Automated count")},
    "mcv": {"any": ("787-2", "MCV [Entitic volume] by Automated count")},
    "mch": {"any": ("785-6", "MCH [Entitic mass] by Automated count")},
    "mchc": {"any": ("786-4", "MCHC [Mass/volume] by Automated count")},
    "rdw": {"any": ("788-0", "Erythrocyte distribution width [Ratio] by Automated count")},
    "plt": {"any": ("777-3", "Platelets [#/volume] in Blood by Automated count")},
    "mpv": {"any": ("32623-1", "Platelet mean volume [Entitic volume] in Blood by Automated count")},
    "neut": {"pct": ("770-8", "Neutrophils/100 leukocytes in Blood by Automated count"),
             "abs": ("751-8", "Neutrophils [#/volume] in Blood by Automated count")},
    "lymph": {"pct": ("736-9", "Lymphocytes/100 leukocytes in Blood by Automated count"),
              "abs": ("731-0", "Lymphocytes [#/volume] in Blood by Automated count")},
    "mono": {"pct": ("5905-5", "Monocytes/100 leukocytes in Blood by Automated count"),
             "abs": ("742-7", "Monocytes [#/volume] in Blood by Automated count")},
    "eos": {"pct": ("713-8", "Eosinophils/100 leukocytes in Blood by Automated count"),
            "abs": ("711-2", "Eosinophils [#/volume] in Blood by Automated count")},
    "baso": {"pct": ("706-2", "Basophils/100 leukocytes in Blood by Automated count"),
             "abs": ("704-7", "Basophils [#/volume] in Blood by Automated count")},
    "esr": {"any": ("4537-7", "Erythrocyte sedimentation rate by Westergren method")},
    # chemistry
    "glucose": {"mass": ("2345-7", "Glucose [Mass/volume] in Serum or Plasma"),
                "molar": ("14749-6", "Glucose [Moles/volume] in Serum or Plasma")},
    "bun": {"mass": ("3094-0", "Urea nitrogen [Mass/volume] in Serum or Plasma")},
    "urea": {"mass": ("3091-6", "Urea [Mass/volume] in Serum or Plasma"),
             "molar": ("22664-7", "Urea [Moles/volume] in Serum or Plasma")},
    "creatinine": {"mass": ("2160-0", "Creatinine [Mass/volume] in Serum or Plasma"),
                   "molar": ("14682-9", "Creatinine [Moles/volume] in Serum or Plasma")},
    "egfr": {"any": ("98979-8", "Glomerular filtration rate/1.73 sq M.predicted [Volume Rate/Area] in Serum, Plasma or Blood by Creatinine-based formula (CKD-EPI 2021)")},
    "sodium": {"any": ("2951-2", "Sodium [Moles/volume] in Serum or Plasma")},
    "potassium": {"any": ("2823-3", "Potassium [Moles/volume] in Serum or Plasma")},
    "chloride": {"any": ("2075-0", "Chloride [Moles/volume] in Serum or Plasma")},
    "co2": {"any": ("2028-9", "Carbon dioxide, total [Moles/volume] in Serum or Plasma")},
    "bicarbonate": {"any": ("1963-6", "Bicarbonate [Moles/volume] in Serum or Plasma")},
    "calcium": {"mass": ("17861-6", "Calcium [Mass/volume] in Serum or Plasma"),
                "molar": ("2000-8", "Calcium [Moles/volume] in Serum or Plasma")},
    "magnesium": {"mass": ("19123-9", "Magnesium [Mass/volume] in Serum or Plasma"),
                  "molar": ("2601-3", "Magnesium [Moles/volume] in Serum or Plasma")},
    "phosphorus": {"mass": ("2777-1", "Phosphate [Mass/volume] in Serum or Plasma"),
                   "molar": ("14879-1", "Phosphate [Moles/volume] in Serum or Plasma")},
    "protein": {"any": ("2885-2", "Protein [Mass/volume] in Serum or Plasma")},
    "albumin": {"any": ("1751-7", "Albumin [Mass/volume] in Serum or Plasma")},
    "globulin": {"any": ("10834-0", "Globulin [Mass/volume] in Serum by calculation")},
    "ag_ratio": {"any": ("1759-0", "Albumin/Globulin [Mass Ratio] in Serum or Plasma")},
    "bili_total": {"mass": ("1975-2", "Bilirubin.total [Mass/volume] in Serum or Plasma"),
                   "molar": ("14631-6", "Bilirubin.total [Moles/volume] in Serum or Plasma")},
    "bili_direct": {"mass": ("1968-7", "Bilirubin.direct [Mass/volume] in Serum or Plasma"),
                    "molar": ("14629-0", "Bilirubin.direct [Moles/volume] in Serum or Plasma")},
    "alp": {"any": ("6768-6", "Alkaline phosphatase [Enzymatic activity/volume] in Serum or Plasma")},
    "alt": {"any": ("1742-6", "Alanine aminotransferase [Enzymatic activity/volume] in Serum or Plasma")},
    "ast": {"any": ("1920-8", "Aspartate aminotransferase [Enzymatic activity/volume] in Serum or Plasma")},
    "ggt": {"any": ("2324-2", "Gamma glutamyl transferase [Enzymatic activity/volume] in Serum or Plasma")},
    "ldh": {"any": ("2532-0", "Lactate dehydrogenase [Enzymatic activity/volume] in Serum or Plasma")},
    "ck": {"any": ("2157-6", "Creatine kinase [Enzymatic activity/volume] in Serum or Plasma")},
    "amylase": {"any": ("1798-8", "Amylase [Enzymatic activity/volume] in Serum or Plasma")},
    "lipase": {"any": ("3040-3", "Lipase [Enzymatic activity/volume] in Serum or Plasma")},
    "uric_acid": {"mass": ("3084-1", "Urate [Mass/volume] in Serum or Plasma"),
                  "molar": ("14933-6", "Urate [Moles/volume] in Serum or Plasma")},
    # lipids
    "chol": {"mass": ("2093-3", "Cholesterol [Mass/volume] in Serum or Plasma"),
             "molar": ("14647-2", "Cholesterol [Moles/volume] in Serum or Plasma")},
    "hdl": {"mass": ("2085-9", "Cholesterol in HDL [Mass/volume] in Serum or Plasma"),
            "molar": ("14646-4", "Cholesterol in HDL [Moles/volume] in Serum or Plasma")},
    "ldl": {"mass": ("13457-7", "Cholesterol in LDL [Mass/volume] in Serum or Plasma by calculation"),
            "molar": ("22748-8", "Cholesterol in LDL [Moles/volume] in Serum or Plasma")},
    "tg": {"mass": ("2571-8", "Triglyceride [Mass/volume] in Serum or Plasma"),
           "molar": ("14927-8", "Triglyceride [Moles/volume] in Serum or Plasma")},
    "non_hdl": {"any": ("43396-1", "Cholesterol non HDL [Mass/volume] in Serum or Plasma")},
    "vldl": {"any": ("13458-5", "Cholesterol in VLDL [Mass/volume] in Serum or Plasma by calculation")},
    "chol_hdl_ratio": {"any": ("9830-1", "Cholesterol.total/Cholesterol in HDL [Mass Ratio] in Serum or Plasma")},
    # diabetes, thyroid, iron, vitamins, inflammation, coagulation
    "hba1c": {"pct": ("4548-4", "Hemoglobin A1c/Hemoglobin.total in Blood"),
              "molar": ("59261-8", "Hemoglobin A1c/Hemoglobin.total in Blood by IFCC protocol")},
    "tsh": {"any": ("3016-3", "Thyrotropin [Units/volume] in Serum or Plasma")},
    "ft4": {"any": ("3024-7", "Thyroxine (T4) free [Mass/volume] in Serum or Plasma")},
    "ft3": {"any": ("3051-0", "Triiodothyronine (T3) Free [Mass/volume] in Serum or Plasma")},
    "iron": {"any": ("2498-4", "Iron [Mass/volume] in Serum or Plasma")},
    "tibc": {"any": ("2500-7", "Iron binding capacity [Mass/volume] in Serum or Plasma")},
    "tsat": {"any": ("2502-3", "Iron saturation [Mass Fraction] in Serum or Plasma")},
    "ferritin": {"any": ("2276-4", "Ferritin [Mass/volume] in Serum or Plasma")},
    "transferrin": {"any": ("3034-6", "Transferrin [Mass/volume] in Serum or Plasma")},
    "b12": {"any": ("2132-9", "Cobalamin (Vitamin B12) [Mass/volume] in Serum or Plasma")},
    "folate": {"any": ("2284-8", "Folate [Mass/volume] in Serum or Plasma")},
    "vit_d": {"any": ("62292-8", "25-Hydroxyvitamin D2+D3 [Mass/volume] in Serum or Plasma")},
    "crp": {"any": ("1988-5", "C reactive protein [Mass/volume] in Serum or Plasma")},
    "hs_crp": {"any": ("30522-7", "C reactive protein [Mass/volume] in Serum or Plasma by High sensitivity method")},
    "inr": {"any": ("6301-6", "INR in Platelet poor plasma by Coagulation assay")},
    "pt": {"any": ("5902-2", "Prothrombin time (PT)")},
    "aptt": {"any": ("3173-2", "aPTT in Blood by Coagulation assay")},
    "fibrinogen": {"any": ("3255-7", "Fibrinogen [Mass/volume] in Platelet poor plasma by Coagulation assay")},
    "psa": {"any": ("2857-1", "Prostate specific Ag [Mass/volume] in Serum or Plasma")},
}

# Printed names per analyte key (English, RO, ES, DE, FR, abbreviations). Matched normalised.
NAMES: dict[str, list[str]] = {
    "wbc": ["wbc", "white blood cells", "white blood cell count", "white cell count", "leukocytes", "leucocytes",
            "leucocite", "leucocitos", "leukozyten", "globules blancs", "total wbc"],
    "rbc": ["rbc", "red blood cells", "red blood cell count", "red cell count", "erythrocytes", "eritrocite",
            "hematii", "hematies", "eritrocitos", "erythrozyten", "globules rouges"],
    "hgb": ["hemoglobin", "haemoglobin", "hgb", "hb", "hemoglobina", "hamoglobin", "hemoglobine"],
    "hct": ["hematocrit", "haematocrit", "hct", "hematocrito", "hamatokrit", "hematocrite", "pcv"],
    "mcv": ["mcv", "mean corpuscular volume", "vem", "vcm", "vgm"],
    "mch": ["mch", "mean corpuscular hemoglobin", "hem", "hcm", "tcmh"],
    "mchc": ["mchc", "chem", "chcm", "ccmh"],
    "rdw": ["rdw", "rdw cv", "red cell distribution width", "ide"],
    "plt": ["platelets", "platelet count", "plt", "thrombocytes", "trombocite", "plaquetas", "thrombozyten",
            "plaquettes"],
    "mpv": ["mpv", "mean platelet volume", "vtm", "vpm"],
    "neut": ["neutrophils", "neutrophil", "neut", "neuts", "neutrofile", "neutrofilos", "neutrophile",
             "granulocytes neutrophiles", "polynucleaires neutrophiles", "neutrophiles", "segs"],
    "lymph": ["lymphocytes", "lymphs", "lymph", "limfocite", "linfocitos", "lymphozyten"],
    "mono": ["monocytes", "monos", "mono", "monocite", "monocitos", "monozyten"],
    "eos": ["eosinophils", "eos", "eozinofile", "eosinofilos", "eosinophile", "polynucleaires eosinophiles",
            "eosinophiles"],
    "baso": ["basophils", "baso", "basos", "bazofile", "basofilos", "basophile", "polynucleaires basophiles",
             "basophiles"],
    "esr": ["esr", "sed rate", "erythrocyte sedimentation rate", "vsh", "vsg", "bsg", "vs",
            "vitesse de sedimentation"],
    "glucose": ["glucose", "fasting glucose", "glucose fasting", "glucose serum", "blood glucose", "glicemie",
                "glucosa", "glukose", "glucose nuchtern", "glycemie", "glycemie a jeun", "plasma glucose"],
    "bun": ["bun", "urea nitrogen", "blood urea nitrogen", "azot ureic", "azot ureic bun"],
    "urea": ["urea", "uree", "harnstoff", "uree sanguine", "serum urea"],
    "creatinine": ["creatinine", "creatinina", "kreatinin", "creatinine serum", "creatinina serica"],
    "egfr": ["egfr", "estimated gfr", "gfr estimated", "egfr ckd epi", "estimated glomerular filtration rate",
             "rata de filtrare glomerulara estimata", "rfg estimata", "filtrado glomerular estimado",
             "fge", "dfg estime", "dfg", "egfr if non african am"],
    "sodium": ["sodium", "na", "sodiu", "sodio", "natrium"],
    "potassium": ["potassium", "k", "potasiu", "potasio", "kalium"],
    "chloride": ["chloride", "cl", "clor", "cloro", "chlorid", "chlore", "chlorure"],
    "co2": ["co2", "carbon dioxide", "carbon dioxide total", "total co2"],
    "bicarbonate": ["bicarbonate", "bicarbonat", "bicarbonato", "hydrogencarbonat", "hco3"],
    "calcium": ["calcium", "ca", "calciu", "calciu seric", "calciu seric total", "calcio", "calcium total",
                "calcemie"],
    "magnesium": ["magnesium", "mg", "magneziu", "magnesio", "magnesemie"],
    "phosphorus": ["phosphorus", "phosphate", "fosfor", "fosforo", "phosphat", "phosphore", "phosphatemie"],
    "protein": ["total protein", "protein total", "proteine totale", "proteinas totales", "gesamteiweiss",
                "proteines totales", "protidemie"],
    "albumin": ["albumin", "albumina", "albumina serica", "albumine", "albumin serum"],
    "globulin": ["globulin", "globulin total", "globuline", "globulina"],
    "ag_ratio": ["a g ratio", "albumin globulin ratio", "a g"],
    "bili_total": ["bilirubin total", "total bilirubin", "bilirubina totala", "bilirrubina total",
                   "bilirubin gesamt", "bilirubine totale"],
    "bili_direct": ["bilirubin direct", "direct bilirubin", "bilirubina directa", "bilirrubina directa",
                    "bilirubin direkt", "bilirubine conjuguee", "bilirubine directe"],
    "alp": ["alkaline phosphatase", "alk phos", "alp", "fosfataza alcalina", "fosfatasa alcalina",
            "alkalische phosphatase", "phosphatases alcalines", "phosphatase alcaline", "pal"],
    "alt": ["alt", "alt sgpt", "sgpt", "alanine aminotransferase", "alat", "tgp", "alt tgp", "gpt", "alt gpt",
            "alat tgp", "alat sgpt"],
    "ast": ["ast", "ast sgot", "sgot", "aspartate aminotransferase", "asat", "tgo", "ast tgo", "got",
            "ast got", "asat tgo", "asat sgot"],
    "ggt": ["ggt", "gamma gt", "gamma glutamyl transferase", "gama gt", "gamma glutamiltransferaza", "y gt",
            "ggt gamma gt"],
    "ldh": ["ldh", "ld", "lactate dehydrogenase", "lactat dehidrogenaza", "ldh lactato deshidrogenasa"],
    "ck": ["ck", "cpk", "creatine kinase", "creatin kinaza", "creatina quinasa"],
    "amylase": ["amylase", "amilaza", "amilasa"],
    "lipase": ["lipase", "lipaza", "lipasa"],
    "uric_acid": ["uric acid", "acid uric", "acido urico", "harnsaure", "acide urique", "uricemie"],
    "chol": ["cholesterol total", "total cholesterol", "cholesterol", "colesterol total", "colesterol",
             "cholesterin gesamt", "gesamtcholesterin", "cholesterol total serique"],
    "hdl": ["hdl", "hdl cholesterol", "cholesterol hdl", "hdl colesterol", "colesterol hdl", "hdl cholesterin",
            "hdl c", "hdl chol"],
    "ldl": ["ldl", "ldl cholesterol", "cholesterol ldl", "ldl colesterol", "colesterol ldl", "ldl cholesterin",
            "ldl c", "ldl chol calc", "ldl chol calc nih", "ldl calculated", "ldl cholesterol calc"],
    "tg": ["triglycerides", "triglyceride", "trigliceride", "trigliceridos", "triglyceride serum",
           "triglyceriden", "triglycerides seriques"],
    "non_hdl": ["non hdl cholesterol", "non hdl", "cholesterol non hdl", "non hdl c"],
    "vldl": ["vldl", "vldl cholesterol", "vldl cholesterol cal"],
    "chol_hdl_ratio": ["chol hdl ratio", "cholesterol hdl ratio", "total cholesterol hdl ratio",
                       "t chol hdl ratio"],
    "hba1c": ["hba1c", "hemoglobin a1c", "haemoglobin a1c", "a1c", "glycated hemoglobin", "glycated haemoglobin",
              "hemoglobina glicata", "hemoglobina glicosilata", "hemoglobina glicada", "hemoglobine glyquee",
              "hba1c ifcc", "hba1c dcct"],
    "tsh": ["tsh", "thyroid stimulating hormone", "tsh ultrasensitive", "tirotropina", "thyreotropin"],
    "ft4": ["free t4", "ft4", "t4 free", "t4 libre", "t4 libera", "freies t4", "thyroxine free"],
    "ft3": ["free t3", "ft3", "t3 free", "t3 libre", "t3 libera", "freies t3"],
    "iron": ["iron", "iron total", "serum iron", "fier", "fier seric", "hierro", "eisen", "fer", "fer serique",
             "sideremie"],
    "tibc": ["tibc", "iron binding capacity", "total iron binding capacity", "iron bind cap tibc"],
    "tsat": ["saturation", "iron saturation", "transferrin saturation", "saturation transferrin",
             "saturacion de transferrina", "indice de saturacion", "transferrinsattigung",
             "coefficient de saturation", "coefficient de saturation de la transferrine", "tsat"],
    "ferritin": ["ferritin", "feritina", "ferritina", "ferritine"],
    "transferrin": ["transferrin", "transferina", "transferrina", "transferrine"],
    "b12": ["vitamin b12", "b12", "vitamina b12", "cobalamin", "vitamine b12"],
    "folate": ["folate", "folic acid", "acid folic", "acido folico", "folsaure", "folates", "folate serum"],
    "vit_d": ["vitamin d", "vitamin d 25 hydroxy", "25 oh vitamin d", "25 hydroxyvitamin d", "vitamina d",
              "vitamina d 25 oh", "25 oh vitamina d", "vitamin d 25 oh", "25 oh vitamin d3", "vitamine d",
              "25 oh vitamine d"],
    "crp": ["crp", "c reactive protein", "proteina c reactiva", "c reaktives protein", "proteine c reactive"],
    "hs_crp": ["hs crp", "hscrp", "crp hs", "high sensitivity crp", "c reactive protein cardiac",
               "proteina c reactiva ultrasensibila"],
    "inr": ["inr"],
    "pt": ["pt", "prothrombin time", "timp de protrombina", "tiempo de protrombina", "quick"],
    "aptt": ["aptt", "ptt", "activated partial thromboplastin time", "apt", "tca"],
    "fibrinogen": ["fibrinogen", "fibrinogeno", "fibrinogene"],
    "psa": ["psa", "prostate specific antigen", "psa total"],
}

# Words that never change which analyte a row is.
_NOISE = {"serum", "seric", "serica", "serico", "plasma", "plasmatic", "sanguin", "s", "p", "b", "blood",
          "level", "nivel", "valor", "nih"}
_PCT_WORDS = {"%", "percent", "pct", "procent", "porcentaje", "pourcentage", "relative"}
_ABS_WORDS = {"absolute", "abs", "absolut", "absoluto", "absolue", "count", "nr", "numar", "#"}
_DIFF = {"neut", "lymph", "mono", "eos", "baso"}
_MOLAR_UNITS = re.compile(r"(?i)\b(m|µ|u|n|p)?mol\b|mol/")


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("ß", "ss").replace("%", " % ").replace("#", " # ")
    return re.sub(r"[^a-z0-9%#]+", " ", text).strip()


def _key(text: str) -> str:
    """Word-order-free key: 'IRON, TOTAL' and 'Total iron' share one."""
    words = [w for w in _norm(text).split() if w not in _NOISE and w not in _PCT_WORDS and w not in _ABS_WORDS]
    return " ".join(sorted(words))


_INDEX: dict[str, str] = {}
for _analyte, _names in NAMES.items():
    for _n in _names:
        _INDEX.setdefault(_key(_n), _analyte)


def _lookup_analyte(name: str) -> str | None:
    key = _key(name)
    if key in _INDEX:
        return _INDEX[key]
    # "Azot ureic (BUN)", "ALT (SGPT)", "LDL Chol Calc (NIH)": try the text outside and inside brackets.
    outside = re.sub(r"\([^)]*\)", " ", name)
    if _key(outside) in _INDEX:
        return _INDEX[_key(outside)]
    for inside in re.findall(r"\(([^)]*)\)", name):
        if _key(inside) in _INDEX:
            return _INDEX[_key(inside)]
    return None


def loinc_for(name: str | None, unit: str | None = None) -> tuple[str, str] | None:
    """(code, display) for a printed analyte name and unit, or None when unsure."""
    if not name or not name.strip():
        return None
    analyte = _lookup_analyte(name)
    if analyte is None:
        return None
    options = CODES[analyte]
    if "any" in options:
        return options["any"]
    words = set(_norm(name).split())
    unit_text = (unit or "").strip()
    if analyte in _DIFF or "pct" in options:
        if words & _PCT_WORDS or unit_text == "%":
            kind = "pct"
        elif words & _ABS_WORDS or (unit_text and unit_text != "%"):
            kind = "abs"
        else:
            return None  # a differential row with no unit and no hint: % or count is unknown
        if kind == "abs" and "abs" not in options:  # HbA1c: "mmol/mol" is the IFCC form
            kind = "molar" if _MOLAR_UNITS.search(unit_text) else "pct"
        return options.get(kind)
    if _MOLAR_UNITS.search(unit_text):
        return options.get("molar")
    return options.get("mass")
