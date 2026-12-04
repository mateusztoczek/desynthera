


SELECT TOP (20)
    e.EncounterId,
    e.StartDate,
    e.EncounterClass,
    e.Description,
    (SELECT COUNT(*) FROM dbo.CONDITIONS c
     WHERE c.EncounterId = e.EncounterId) AS ConditionsCount,
    (SELECT COUNT(*) FROM dbo.OBSERVATIONS o
     WHERE o.EncounterId = e.EncounterId) AS ObservationsCount,
    (SELECT COUNT(*) FROM dbo.PROCEDURES p
     WHERE p.EncounterId = e.EncounterId) AS ProceduresCount,
    (SELECT COUNT(*) FROM dbo.MEDICATIONS m
     WHERE m.EncounterId = e.EncounterId) AS MedicationsCount
FROM dbo.ENCOUNTERS e
ORDER BY e.StartDate DESC;


SELECT
    ObservationDate,
    Category,
    Code,
    Description,
    Value,
    Units,
    Type
FROM dbo.OBSERVATIONS
WHERE EncounterId =
    '6333C2D4-B8CF-959C-78C0-73CE4E88C02A'
ORDER BY ObservationDate;



select count(*) from [CLAIMS_TRANSACTIONS];



select * from dbo."MEDICATIONS"


DECLARE @effective_date DATETIME2 =
    '2022-04-01';

SELECT TOP (20)
    Code,
    Description,
    COUNT(*) AS ActiveMedications
FROM dbo.MEDICATIONS
WHERE StartDate <= @effective_date
  AND (EndDate IS NULL OR EndDate >= @effective_date)
GROUP BY Code, Description
ORDER BY ActiveMedications DESC;



select distinct MedicationId from dbo.[MEDICATIONS] where [code]= 314076



SELECT COUNT(*) FROM dbo.ztb_probka_obs;
SELECT COUNT(*) FROM dbo.ztb_wzorzec;



SELECT COUNT(*) AS pozostale_obserwacje
FROM dbo.OBSERVATIONS
WHERE ObservationDate = '2099-01-01';

SELECT COUNT(*) AS pozostale_transakcje
FROM dbo.CLAIMS_TRANSACTIONS
WHERE FromDate = '2099-01-01';

SELECT COUNT(*) AS pozostali_pacjenci
FROM dbo.PATIENTS
WHERE PatientId IN (
    '00000000-0000-4000-8000-000000000001',
    '00000000-0000-4000-8000-000000000002'
);