"""Tool and parameter descriptions: prompt surface read by the model (architecture.md 4.2.8)."""

from __future__ import annotations

from typing import Final

_CONTRACT: Final = (
    " Every call returns one JSON object. Read `status` first: `error` means no data was "
    "retrieved (see `error.cause`), never that nothing is recorded. `total` is the number of "
    "matching resources and `items` holds at most `limit` of them; when `complete` is false "
    "the list is partial, so say so or narrow the filters. Cite the `reference` of every item "
    "you use. Values are as recorded in the source, units included."
)

PATIENT_ID: Final = (
    "FHIR id of the patient, as returned by search_patients (a leading 'Patient/' is accepted)."
)
DATE_FROM: Final = "Earliest date to include, YYYY-MM-DD."
DATE_TO: Final = "Latest date to include, YYYY-MM-DD."

SEARCH_PATIENTS: Final = (
    "Find patients by name and/or birth date. Returns for each match its id, name, birthDate "
    "and gender. A name word matches the start of a given or family name, ignoring case "
    "(for example 'grady' matches 'Grady603'). If several patients match, none is chosen "
    "for you: do not pick one; the conversation has no follow-up turn, so refuse, say "
    "how many patients match and ask for the patient ID, without listing them." + _CONTRACT
)
SEARCH_NAME: Final = (
    "One to four words of the patient's name (given or family), 100 characters at most."
)
SEARCH_BIRTH_DATE: Final = "Birth date, YYYY-MM-DD."

GET_PATIENT_OVERVIEW: Final = (
    "Demographics of one patient: name, gender, birthDate and deceased status, from the "
    "Patient resource. It contains no clinical lists; use the other tools for those." + _CONTRACT
)

GET_MEDICATIONS: Final = (
    "Medication orders (MedicationRequest) of one patient, most recent first, each with its "
    "status, dosage, reasons and the resolved medication code. Use `status` to narrow." + _CONTRACT
)
MEDICATION_STATUS: Final = "Only orders with this status."

GET_OBSERVATIONS: Final = (
    "Observations of one patient (laboratory results, vital signs, social history, surveys), "
    "most recent first, with value and unit as recorded. A patient can have thousands: narrow "
    "with `code`, `category` or dates." + _CONTRACT
)
OBSERVATION_CODE: Final = (
    "Observation code, either 'code' or 'system|code' (for example 'http://loinc.org|4548-4')."
)
OBSERVATION_CATEGORY: Final = "Observation category."

GET_CONDITIONS: Final = (
    "Conditions (diagnoses, problems) of one patient, most recent first, with clinical status, "
    "code and onset. Use `clinical_status` to narrow." + _CONTRACT
)
CONDITION_STATUS: Final = "Only conditions with this clinical status."

GET_ALLERGIES: Final = (
    "Allergies and intolerances of one patient, most recent first, with status, criticality, "
    "substance code and reactions. An empty complete result means none is recorded." + _CONTRACT
)

GET_ENCOUNTERS: Final = (
    "Encounters (visits, admissions) of one patient, most recent first, with class, type, "
    "period and reasons. Use dates to narrow." + _CONTRACT
)

CHECK_INTERACTION: Final = (
    "Look up a drug-drug interaction in a small curated table that lists only selected pairs "
    "(not a complete interaction database). Give two drugs, each as a drug name (for example "
    "the display text of a recorded medication) or the RxNorm code of a recorded medication; a "
    "combination "
    "product is split into its ingredients and the order of the two drugs does not matter. "
    "It does not read any patient record. Each item is one table entry: `interaction` quotes "
    "a U.S. FDA drug label verbatim, `severity` names the label section where the statement "
    "appears (not a clinical grade), and `source` identifies the label; cite its `reference` "
    "(`Interaction/<id>`). If `items` is empty the "
    "message says there is no entry in the curated table: report exactly that and never say "
    "that the drugs do not interact or are safe together." + _CONTRACT
)
DRUG_TEXT: Final = (
    "A drug name or the display text of a recorded medication, or the RxNorm code (digits) of "
    "a recorded medication, 1 to 200 characters."
)
