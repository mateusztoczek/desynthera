import pyodbc
import os
import uuid
from decimal import Decimal
from datetime import datetime
from etl.transformation import p_generate_uuid


SQLSERVER_SAMPLES= ('ztb_probka_pac', 'ztb_probka_obs', 'ztb_kopia_obs', 'ztb_kopia_ct','ztb_kopia_pac', 'ztb_kopia_alg', 'ztb_wzorzec','ztb_kopia_z2_claims','ztb_kopia_z2_enc','ztb_kopia_z3_cond', 'ztb_kopia_z3_proc', 'ztb_kopia_z3_obs','ztb_kopia_z4_pat', 
    'ztb_kopia_z4_enc', 'ztb_kopia_z4_alg','ztb_kopia_z4_cond', 'ztb_kopia_z4_obs', 'ztb_kopia_z4_proc','ztb_kopia_z4_med', 'ztb_kopia_z4_claims', 'ztb_kopia_z4_ct'
)

SQLSERVER_IDXS= (('ENCOUNTERS','PatientId'), ('ALLERGIES','PatientId'), ('ALLERGIES','EncounterId'),('CONDITIONS','PatientId'), ('CONDITIONS','EncounterId'),('OBSERVATIONS','PatientId'), ('OBSERVATIONS','EncounterId'), ('OBSERVATIONS','Code'),('PROCEDURES','PatientId'), ('PROCEDURES','EncounterId'),
    ('MEDICATIONS','PatientId'), ('MEDICATIONS','EncounterId'),('CLAIMS','PatientId'), ('CLAIMS','EncounterId'),('CLAIMS_TRANSACTIONS','ClaimId'), ('CLAIMS_TRANSACTIONS','PatientId'),('CLAIMS_TRANSACTIONS','EncounterId')
)

_OBS_INSERT = """
INSERT INTO dbo.[OBSERVATIONS]([ObservationId],[PatientId],[EncounterId],[ObservationDate],[Category],[Code],[Description],[Value],[Units],[Type])
SELECT ids.NewId,k.[PatientId],k.[EncounterId],'2099-01-01',k.[Category],k.[Code],k.[Description],k.[Value],k.[Units],k.[Type] FROM dbo.[ztb_kopia_obs] k JOIN dbo.[ztb_probka_obs] p ON p.[ObservationId]=k.[ObservationId] JOIN #ids_obs ids ON ids.nr=p.nr WHERE p.nr BETWEEN @lo AND @hi;
"""

_OBS_UPDATE = """
UPDATE o SET o.[Value]=o.[Value]+'1' FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_probka_obs] p ON p.[ObservationId]=o.[ObservationId] WHERE p.nr BETWEEN @lo AND @hi;
"""

_OBS_DELETE = """
DELETE o FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_probka_obs] p ON p.[ObservationId]=o.[ObservationId] WHERE p.nr BETWEEN @lo AND @hi;
"""

_OBS_READ = """
SELECT @v=o.[Value] FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_probka_obs] p ON p.[ObservationId]=o.[ObservationId] WHERE p.nr=@lo;
"""

_OBS_SUM = """
SELECT @s=SUM(CAST(LEN(o.[Value]) AS bigint)) FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_probka_obs] p ON p.[ObservationId]=o.[ObservationId] WHERE p.nr BETWEEN @lo AND @hi;
"""


def fix_observation(observation_id:str , next_val: str):
    conn_str=os.environ["SQLSERVER_CONNECTION"]
    with pyodbc.connect(conn_str, autocommit=False) as conn:
        cur=conn.cursor()
        try:
            cur.execute("""UPDATE dbo.[OBSERVATIONS] SET Value= ? WHERE ObservationId= ? """,next_val,observation_id)
            if cur.rowcount!=1: raise ValueError("Uncorrect numer of rows changed")
            cur.execute("""SELECT Value FROM dbo.[OBSERVATIONS] WHERE ObservationId= ? """, observation_id)
            resp=cur.fetchone()
            conn.commit()

            return resp[0]
        except Exception: 
            conn.rollback()
            raise
        finally:
            cur.close()


def remove_medication(withdrawn_code: str,n_code: str,n_descr: str,n_base_cost: float,eff_date: str,)->int:
    if withdrawn_code==n_code: raise ValueError("Withdrawn code is the same as the new one")
    effective_date =datetime.fromisoformat(eff_date)
    base_cost= Decimal(str(n_base_cost))
    if base_cost< 0: raise ValueError("Base count cant be negative")

    conn_str = os.environ["SQLSERVER_CONNECTION"]
    with pyodbc.connect(conn_str,autocommit=False) as conn:
        cur =conn.cursor()
        try:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            cur.execute("""SELECT MedicationId, PatientId,EncounterId,PayerId, ReasonCode, ReasonDescription FROM dbo.[MEDICATIONS] WITH (UPDLOCK, HOLDLOCK) WHERE Code= ? AND StartDate <= ? AND (EndDate IS NULL OR EndDate > ?)""",withdrawn_code,effective_date,effective_date)
            affected= cur.fetchall()
            if not affected: raise ValueError("No active medications found")
            for medication in affected:
                cur.execute("""UPDATE dbo.[MEDICATIONS] SET EndDate = ? WHERE MedicationId = ? """,effective_date,medication.MedicationId)
                if cur.rowcount!= 1: raise ValueError("One updated expected")
                new_id= str(uuid.uuid5(uuid.NAMESPACE_URL,f"{medication.MedicationId}:{n_code}:{eff_date}"))
                cur.execute("""INSERT INTO dbo.[MEDICATIONS] (MedicationId,PatientId,EncounterId,PayerId,StartDate,EndDate,Code,Description,Base_Cost,Payer_Coverage,Dispenses,TotalCost,ReasonCode,ReasonDescription)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",new_id,medication.PatientId,medication.EncounterId,medication.PayerId,effective_date,None,n_code,n_descr,base_cost,Decimal("0"),1,base_cost,medication.ReasonCode,medication.ReasonDescription)
                if cur.rowcount != 1: raise ValueError("One inserted expected")
            conn.commit()
            return len(affected)

        except Exception:
            conn.rollback()
            raise

        finally:
            cur.close()


def register_patient_death(patient_id: str,died_date: str)->int:
    died_dt=datetime.fromisoformat(died_date)
    conn_str= os.environ["SQLSERVER_CONNECTION"]

    with pyodbc.connect(conn_str, autocommit=False) as conn:
        cur=conn.cursor()
        try:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            cur.execute("""SELECT DeathDate FROM dbo.[PATIENTS] WITH (UPDLOCK, HOLDLOCK) WHERE PatientId = ? """,patient_id)
            patient= cur.fetchone()
            if patient is None: raise ValueError("No patient")
            if patient.DeathDate is not None: raise ValueError("Patient already DEAD")
            cur.execute("""UPDATE dbo.[PATIENTS] SET DeathDate = ? WHERE PatientId = ? """,died_dt,patient_id)
            if cur.rowcount!=1: raise ValueError("Expected one updated patient")

            cur.execute("""UPDATE dbo.[MEDICATIONS] SET EndDate = ? WHERE PatientId = ? AND StartDate <= ?  AND (EndDate IS NULL OR EndDate > ?)""",died_dt,patient_id,died_dt,died_dt)
            medications_closed= cur.rowcount
            conn.commit()
            return medications_closed

        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def register_new_allergy(patient_id: str,encounter_id:str, a_code:str, a_descr:str, a_eff_date:str, a_codes: list[str], a_system:str="Unknown")->int:
    a_eff_dt=datetime.fromisoformat(a_eff_date)
    conn_str= os.environ["SQLSERVER_CONNECTION"]

    with pyodbc.connect(conn_str, autocommit=False) as conn:
        cur=conn.cursor()
        try:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            cur.execute("SET XACT_ABORT ON")
            cur.execute("""SELECT PatientId FROM dbo.[PATIENTS] WITH (UPDLOCK, HOLDLOCK) WHERE PatientId = ? """,patient_id)
            patient= cur.fetchone()
            if patient is None: raise ValueError("No patient")
            cur.execute("""SELECT EncounterId, PatientId FROM dbo.[ENCOUNTERS] WITH (UPDLOCK, HOLDLOCK) WHERE EncounterId = ? """,encounter_id)
            encounter= cur.fetchone()
            if encounter is None: raise ValueError("No registered encounter")
            if str(encounter.PatientId).lower()!=patient_id.lower(): raise ValueError("Encounter is aligned to another patient")

            cur.execute("""SELECT AllergiesId FROM dbo.[ALLERGIES] WHERE PatientId = ? AND Code = ? AND StartDate <= ? AND (EndDate IS NULL OR EndDate > ?) """,patient_id,a_code,a_eff_dt,a_eff_dt)
            existing=cur.fetchone()
            if existing is not None: raise ValueError("Allergy already registered")
            new_id=str(uuid.uuid5(uuid.NAMESPACE_URL,f"{patient_id}:{encounter_id}:{a_code}:{a_eff_date}"))
            cur.execute("""INSERT INTO dbo.[ALLERGIES] (AllergiesId,PatientId,EncounterId,StartDate,Code,[System],Description)
                VALUES (?, ?, ?, ?, ?, ?, ?) """,new_id,patient_id,encounter_id,a_eff_dt,a_code,a_system,a_descr)

            if cur.rowcount!=1: raise ValueError("Expected one inserted allergy")
            medications_closed=0
            if a_codes:
                placeholders=", ".join("?" for _ in a_codes)
                cur.execute(f"""UPDATE dbo.[MEDICATIONS] SET EndDate = ? WHERE PatientId = ? AND StartDate <= ? AND (EndDate IS NULL OR EndDate > ?)
                    AND Code IN ({placeholders}) """,a_eff_dt,patient_id,a_eff_dt,a_eff_dt,*a_codes)
                medications_closed=cur.rowcount

            conn.commit()
            return medications_closed

        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def prepare_samples():
    conn_str=os.environ["SQLSERVER_CONNECTION"]
    with pyodbc.connect(conn_str,autocommit=False) as conn:
        cur=conn.cursor()
        try:
            cur.execute("SET XACT_ABORT ON")
            for name in SQLSERVER_SAMPLES: cur.execute(f"DROP TABLE IF EXISTS dbo.[{name}]")

            cur.execute("SELECT COUNT_BIG(*) FROM dbo.[PATIENTS]")
            cur_resp=cur.fetchone()
            if cur_resp is None: raise ValueError("No value returend")
            resp_nbm=(cur_resp[0]+9)//10

            cur.execute("""SELECT TOP (?) CAST(ROW_NUMBER() OVER (ORDER BY CONVERT(char(36),[PatientId]) COLLATE Latin1_General_100_BIN2) AS int) AS nr, [PatientId] INTO dbo.[ztb_probka_pac] FROM dbo.[PATIENTS] ORDER BY CONVERT(char(36),[PatientId]) COLLATE Latin1_General_100_BIN2""",resp_nbm)
            cur.execute("""CREATE UNIQUE INDEX [IX_ztb_probka_pac_nr] ON dbo.[ztb_probka_pac] ([nr])""")
            cur.execute("""CREATE UNIQUE INDEX [IX_ztb_probka_pac_id] ON dbo.[ztb_probka_pac] ([PatientId])""")
            cur.execute("""SELECT TOP (1000) CAST(ROW_NUMBER() OVER (ORDER BY CONVERT(char(36),[ObservationId]) COLLATE Latin1_General_100_BIN2) AS int) AS nr, [ObservationId] INTO dbo.[ztb_probka_obs] FROM dbo.[OBSERVATIONS] WHERE [Type]='numeric' ORDER BY CONVERT(char(36),[ObservationId]) COLLATE Latin1_General_100_BIN2""")
            cur.execute("""CREATE UNIQUE INDEX [IX_ztb_probka_obs_nr] ON dbo.[ztb_probka_obs] ([nr])""")
            cur.execute("""CREATE UNIQUE INDEX [IX_ztb_probka_obs_id] ON dbo.[ztb_probka_obs] ([ObservationId])""")
            cur.execute("""SELECT o.* INTO dbo.[ztb_kopia_obs] FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_probka_obs] p ON p.[ObservationId]=o.[ObservationId]""")
            cur.execute("""CREATE UNIQUE INDEX [IX_ztb_kopia_obs_id] ON dbo.[ztb_kopia_obs] ([ObservationId])""")
            cur.execute("""SELECT ct.* INTO dbo.[ztb_kopia_ct] FROM dbo.[CLAIMS_TRANSACTIONS] ct JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=ct.[PatientId]""")
            cur.execute("""CREATE UNIQUE INDEX [IX_ztb_kopia_ct_id] ON dbo.[ztb_kopia_ct] ([ClaimTransactionId])""")
            cur.execute("""SELECT pa.* INTO dbo.[ztb_kopia_pac] FROM dbo.[PATIENTS] pa JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=pa.[PatientId] WHERE p.nr=1""")
            cur.execute("""SELECT TOP (1) * INTO dbo.[ztb_kopia_alg] FROM dbo.[ALLERGIES] ORDER BY CONVERT(char(36),[AllergiesId]) COLLATE Latin1_General_100_BIN2""")
            cur.execute("""SELECT TOP (1) e.[OrganizationId],e.[ProviderId],e.[PayerId] INTO dbo.[ztb_wzorzec] FROM dbo.[ENCOUNTERS] e JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=e.[PatientId] WHERE p.nr=1 ORDER BY CONVERT(char(36),e.[EncounterId]) COLLATE Latin1_General_100_BIN2""")

            sql_cond_copie= (('ztb_kopia_z2_claims','CLAIMS','p.nr<=10'),('ztb_kopia_z2_enc','ENCOUNTERS','p.nr<=10'),('ztb_kopia_z3_cond','CONDITIONS','p.nr<=10 AND t.[EndDate] IS NULL'),('ztb_kopia_z3_proc','PROCEDURES',"p.nr<=10 AND t.[Code]='430193006'"),
                ('ztb_kopia_z3_obs','OBSERVATIONS',"p.nr<=10 AND t.[Code]='8302-2'"),('ztb_kopia_z4_pat','PATIENTS','p.nr=1'),('ztb_kopia_z4_enc','ENCOUNTERS','p.nr=1'),('ztb_kopia_z4_alg','ALLERGIES','p.nr=1'),
                ('ztb_kopia_z4_cond','CONDITIONS','p.nr=1'),('ztb_kopia_z4_obs','OBSERVATIONS','p.nr=1'),('ztb_kopia_z4_proc','PROCEDURES','p.nr=1'),('ztb_kopia_z4_med','MEDICATIONS','p.nr=1'),
                ('ztb_kopia_z4_claims','CLAIMS','p.nr=1'),('ztb_kopia_z4_ct','CLAIMS_TRANSACTIONS','p.nr=1')
            )

            for dest,table,sql_conds in sql_cond_copie:
                cur.execute(f"""SELECT t.* INTO dbo.[{dest}] FROM dbo.[{table}] t JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=t.[PatientId] WHERE {sql_conds}""")

            cur.execute("SELECT COUNT_BIG(*) FROM dbo.[ztb_probka_pac]")
            npac_resp=cur.fetchone()
            if npac_resp is None: raise ValueError("No returned value")
            n_pac=npac_resp[0]
            cur.execute("SELECT COUNT_BIG(*) FROM dbo.[ztb_probka_obs]")
            nobs_resp=cur.fetchone()
            if nobs_resp is None: raise ValueError("No returned value")  
            n_obs=nobs_resp[0]
            cur.execute("SELECT COUNT_BIG(*) FROM dbo.[ztb_kopia_ct]")
            nct_resp=cur.fetchone()
            if nct_resp is None: raise ValueError("No returned value")
            n_ct=nct_resp[0]
            conn.commit()
            return {"probka_pac":n_pac,"probka_obs":n_obs,"kopia_ct":n_ct}

        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def _obs_batch(code):
    body= {"C2": _OBS_INSERT, "C3":_OBS_INSERT,"C4": _OBS_INSERT,"C6": _OBS_INSERT,"R2":_OBS_READ,"R3": _OBS_SUM,"U2": _OBS_UPDATE,"U3": _OBS_UPDATE,
        "U4": _OBS_UPDATE,"D2": _OBS_DELETE, "D3":_OBS_DELETE,"D4": _OBS_DELETE, "D6": _OBS_DELETE,
    }[code]

    if code in ("C4","U4","D4"):return ("DECLARE @lo int=1,@hi int=1000; BEGIN TRAN;\n"+ body +"COMMIT TRAN;")
    count=10 if code in ("C3","R3","U3","D3") else 1000
    batch=100 if count==10 else 1
    header =("DECLARE @v nvarchar(max);\n" if code=="R2" else"DECLARE @s bigint;\n" if code=="R3" else "")
    per_step= code not in ("C6","D6")

    return (header+ "DECLARE @i int=0,@lo int,@hi int;\n"+ ("" if per_step else "BEGIN TRAN;\n")+ f"""WHILE @i < {count}
BEGIN
    SET @lo= @i *{batch}+1;
    SET @hi= @lo +{batch}- 1;
"""
        + ("    BEGIN TRAN;\n" if per_step else "")+body+ ("    COMMIT TRAN;\n" if per_step else "")+ "    SET @i=@i+1;\nEND;\n"+ ("" if per_step else "COMMIT TRAN;")
    )


_SQL = {
    "C1": """INSERT INTO dbo.[PATIENTS]([PatientId],[BirthDate],[DeathDate],[SSN],[FirstName],[LastName],[Suffix],[MaritalStatus],[Race],[Gender],[Address],[City]) 
VALUES ('00000000-0000-4000-8000-000000000001','1990-01-01',NULL,'999-00-0001','Jan','Testowy',NULL,'S','white','M','ul. Testowa 1','Krakow');""",

    "C5": """
INSERT INTO dbo.[CLAIMS_TRANSACTIONS]([ClaimTransactionId],[ClaimId],[PatientId],[EncounterId],[OrganizationId],[ProviderId],[ChargeId],[TransactionType],[Amount],[Method],[FromDate],[ToDate],[ProcedureCode],[Units],[UnitAmount],[DiagnosisRef1],[DiagnosisRef2],
  [DiagnosisRef3],[DiagnosisRef4],[Payments],[Adjustments],[Transfers],[Outstanding],[TransferOutId],[TransferType],[Notes],[LineNote])
SELECT ids.NewId,k.[ClaimId],k.[PatientId],k.[EncounterId],k.[OrganizationId],k.[ProviderId],k.[ChargeId],k.[TransactionType],k.[Amount],k.[Method],'2099-01-01',k.[ToDate],k.[ProcedureCode],k.[Units],k.[UnitAmount],k.[DiagnosisRef1],k.[DiagnosisRef2],
 k.[DiagnosisRef3],k.[DiagnosisRef4],k.[Payments],k.[Adjustments],k.[Transfers],k.[Outstanding],k.[TransferOutId],k.[TransferType],k.[Notes],k.[LineNote]
FROM dbo.[ztb_kopia_ct] k JOIN #ids_ct ids ON ids.SourceId=k.[ClaimTransactionId];
""",

    "R1": """SELECT pa.* FROM dbo.[PATIENTS] pa WHERE pa.[PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);""",
    "R4": """SELECT o.* FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_probka_obs] p ON p.[ObservationId]=o.[ObservationId];""",

    "R5": """SELECT ct.[TransactionType],COUNT_BIG(*) AS liczba,SUM(ct.[Amount]) AS kwota,SUM(ct.[Payments]) AS platnosci,SUM(ct.[Outstanding]) AS zaleglosci
FROM dbo.[CLAIMS_TRANSACTIONS] ct JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=ct.[PatientId] GROUP BY ct.[TransactionType] ORDER BY ct.[TransactionType];""",

    "R6": """
WITH pac AS (
    SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr<=10
),
obs AS (
    SELECT o.[EncounterId],COUNT_BIG(*) AS n FROM dbo.[OBSERVATIONS] o WHERE o.[PatientId] IN (SELECT [PatientId] FROM pac) GROUP BY o.[EncounterId]
    ),
cond AS (
    SELECT c.[EncounterId],COUNT_BIG(*) AS n FROM dbo.[CONDITIONS] c WHERE c.[PatientId] IN (SELECT [PatientId] FROM pac) GROUP BY c.[EncounterId]
),
koszt AS (
    SELECT cl.[EncounterId],SUM(ct.[Amount]) AS kwota FROM dbo.[CLAIMS] cl JOIN dbo.[CLAIMS_TRANSACTIONS] ct ON ct.[ClaimId]=cl.[ClaimId]
    WHERE cl.[PatientId] IN (SELECT [PatientId] FROM pac) GROUP BY cl.[EncounterId]
)
SELECT pa.[PatientId],pa.[LastName], e.[StartDate],e.[Description],COALESCE(obs.n,0) AS obserwacje,COALESCE(cond.n,0) AS rozpoznania,koszt.kwota
FROM pac
JOIN dbo.[PATIENTS] pa ON pa.[PatientId]=pac.[PatientId]
JOIN dbo.[ENCOUNTERS] e ON e.[PatientId]=pa.[PatientId]
LEFT JOIN obs ON obs.[EncounterId]=e.[EncounterId]
LEFT JOIN cond ON cond.[EncounterId]=e.[EncounterId]
LEFT JOIN koszt ON koszt.[EncounterId]=e.[EncounterId]
ORDER BY CONVERT(char(36),pa.[PatientId]) COLLATE Latin1_General_100_BIN2,e.[StartDate];
""",

    "U1": """UPDATE pa SET pa.[Address]=pa.[Address]+' /m. 1' FROM dbo.[PATIENTS] pa WHERE pa.[PatientId]=( SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);""",
    "U5": """UPDATE ct SET ct.[Units]=ct.[Units]+1 FROM dbo.[CLAIMS_TRANSACTIONS] ct JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=ct.[PatientId];""",
    "U6": """UPDATE o SET o.[Value]=o.[Value] FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_probka_obs] p ON p.[ObservationId]=o.[ObservationId];""",
    "D1": """DELETE a FROM dbo.[ALLERGIES] a WHERE a.[AllergiesId]=(SELECT [AllergiesId] FROM dbo.[ztb_kopia_alg]);""",
    "D5": """DELETE ct FROM dbo.[CLAIMS_TRANSACTIONS] ct JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=ct.[PatientId];""",

    "Z1": """
BEGIN TRAN;

INSERT INTO dbo.[PATIENTS]([PatientId],[BirthDate],[DeathDate],[SSN],[FirstName],[LastName],[Suffix],[MaritalStatus],[Race],[Gender],[Address],[City])
VALUES ('00000000-0000-4000-8000-000000000002','1985-05-05',NULL,'999-00-0002','Anna','Przyjeta',NULL,'M','white','F','ul. Szpitalna 2','Krakow');

INSERT INTO dbo.[ENCOUNTERS]([EncounterId],[PatientId],[StartDate],[EndDate],[OrganizationId],[ProviderId],[PayerId],[Code],[Description],[EncounterClass],[Base_Encounter_Cost],[Total_Claim_Cost],[Payer_Coverage],[ReasonCode],[ReasonDescription])
SELECT '00000000-0000-4000-8000-000000000102','00000000-0000-4000-8000-000000000002','2099-01-01 08:00:00','2099-01-01 08:30:00', w.[OrganizationId],w.[ProviderId],w.[PayerId],'185349003','Encounter for check up (procedure)','ambulatory',136.80,136.80,0,NULL,NULL FROM dbo.[ztb_wzorzec] w;

INSERT INTO dbo.[OBSERVATIONS]
 ([ObservationId],[PatientId],[EncounterId],[ObservationDate],
  [Category],[Code],[Description],[Value],[Units],[Type])
SELECT ids.NewId,
       '00000000-0000-4000-8000-000000000002',
       '00000000-0000-4000-8000-000000000102',
       '2099-01-01 08:10:00',
       k.[Category],k.[Code],k.[Description],
       k.[Value],k.[Units],k.[Type]
FROM dbo.[ztb_kopia_obs] k
JOIN dbo.[ztb_probka_obs] p
    ON p.[ObservationId]=k.[ObservationId]
JOIN #ids_z1 ids
    ON ids.Entity='ObservationId' AND ids.nr=p.nr
WHERE p.nr<=10;

INSERT INTO dbo.[CONDITIONS]([ConditionId],[PatientId],[EncounterId],[StartDate],[EndDate],[System],[Code],[Description])
SELECT ids.NewId,'00000000-0000-4000-8000-000000000002','00000000-0000-4000-8000-000000000102','2099-01-01',NULL,'SNOMED-CT',v.Code,v.Description
FROM (VALUES (1,'59621000','Essential hypertension (disorder)'), (2,'44054006','Diabetes mellitus type 2 (disorder)')) v(nr,Code,Description) JOIN #ids_z1 ids ON ids.Entity='ConditionId' AND ids.nr=v.nr;

INSERT INTO dbo.[PROCEDURES]([ProcedureId],[PatientId],[EncounterId],[StartDate],[EndDate],[System],[Code],[Description],[Base_Cost],[ReasonCode],[ReasonDescription])
SELECT ids.NewId,'00000000-0000-4000-8000-000000000002','00000000-0000-4000-8000-000000000102', '2099-01-01 08:15:00','2099-01-01 08:20:00','SNOMED-CT','430193006','Medication reconciliation (procedure)',463.04,NULL,NULL
FROM #ids_z1 ids WHERE ids.Entity='ProcedureId' AND ids.nr=1;

INSERT INTO dbo.[MEDICATIONS]([MedicationId],[PatientId],[EncounterId],[PayerId],[StartDate],[EndDate],[Code],[Description],[Base_Cost],[Payer_Coverage],[Dispenses],[TotalCost],[ReasonCode],[ReasonDescription])
SELECT ids.NewId,'00000000-0000-4000-8000-000000000002','00000000-0000-4000-8000-000000000102',w.[PayerId],'2099-01-01 08:25:00',NULL,'314076','lisinopril 10 MG Oral Tablet',12.50,0,1,12.50,'59621000','Essential hypertension (disorder)'
FROM dbo.[ztb_wzorzec] w JOIN #ids_z1 ids ON ids.Entity='MedicationId' AND ids.nr=1;

INSERT INTO dbo.[CLAIMS]([ClaimId],[PatientId],[ProviderId],[EncounterId],[PrimaryPayerId],[SecondaryPayerId],[CurrentIllnessDate],[ServiceDate],[Diagnosis1],[Diagnosis2],[Status1],[StatusP],[Outstanding1],[OutstandingP],[LastBilledDate1],[LastBilledDateP])
SELECT '00000000-0000-4000-8000-000000000202','00000000-0000-4000-8000-000000000002',w.[ProviderId],'00000000-0000-4000-8000-000000000102',w.[PayerId],NULL,'2099-01-01 08:00:00','2099-01-01 08:00:00','59621000','44054006','BILLED','BILLED',612.34,612.34,'2099-01-01 08:30:00','2099-01-01 08:30:00'
FROM dbo.[ztb_wzorzec] w;

INSERT INTO dbo.[CLAIMS_TRANSACTIONS]([ClaimTransactionId],[ClaimId],[PatientId],[EncounterId],[OrganizationId],[ProviderId],[ChargeId],[TransactionType],[Amount],[Method],[FromDate],[ToDate],[ProcedureCode],
  [Units],[UnitAmount],[DiagnosisRef1],[Payments],[Adjustments],[Transfers],[Outstanding],[Notes])
SELECT ids.NewId,'00000000-0000-4000-8000-000000000202','00000000-0000-4000-8000-000000000002','00000000-0000-4000-8000-000000000102',w.[OrganizationId],w.[ProviderId],
       v.charge,'CHARGE',v.kwota,NULL,'2099-01-01 08:00:00','2099-01-01 08:30:00',v.kod,1,v.kwota,1,0,0,0,v.kwota,v.opis
FROM dbo.[ztb_wzorzec] w
CROSS JOIN (
    VALUES(1,CAST(136.80 AS decimal(18,2)), '185349003','Encounter for check up (procedure)'), (2,CAST(463.04 AS decimal(18,2)), '430193006','Medication reconciliation (procedure)'),(3,CAST(12.50 AS decimal(18,2)),'314076','lisinopril 10 MG Oral Tablet')
) v(charge,kwota,kod,opis)
JOIN #ids_z1 ids ON ids.Entity='ClaimTransactionId' AND ids.nr=v.charge;

COMMIT TRAN;
""",

    "Z2": """
BEGIN TRAN;

INSERT INTO dbo.[CLAIMS_TRANSACTIONS]([ClaimTransactionId],[ClaimId],[PatientId],[EncounterId],[OrganizationId],[ProviderId],[ChargeId],[TransactionType],[Amount],[Method],[FromDate],[ToDate],[ProcedureCode],[Units],[UnitAmount],[DiagnosisRef1],
  [Payments],[Adjustments],[Transfers],[Outstanding],[Notes])
SELECT ids.NewId,ct.[ClaimId],ct.[PatientId],ct.[EncounterId],ct.[OrganizationId],ct.[ProviderId],ct.[ChargeId],'PAYMENT',NULL,'ECHECK','2099-01-01','2099-01-01',ct.[ProcedureCode],ct.[Units],ct.[UnitAmount], ct.[DiagnosisRef1],ct.[Amount],0,0,0,'Z2 doplata'
FROM dbo.[CLAIMS_TRANSACTIONS] ct
JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=ct.[PatientId]
JOIN #ids_z2 ids ON ids.SourceId=ct.[ClaimTransactionId]
WHERE p.nr<=10 AND ct.[TransactionType]='CHARGE';

UPDATE c SET c.[StatusP]='CLOSED', c.[OutstandingP]=0, c.[LastBilledDateP]='2099-01-01' FROM dbo.[CLAIMS] c JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=c.[PatientId] WHERE p.nr<=10;
UPDATE e SET e.[Payer_Coverage]=e.[Total_Claim_Cost] FROM dbo.[ENCOUNTERS] e JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=e.[PatientId] WHERE p.nr<=10;

COMMIT TRAN;
""",

    "Z3": """
BEGIN TRAN;
UPDATE c SET c.[EndDate]='2099-01-01' FROM dbo.[CONDITIONS] c JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=c.[PatientId] WHERE p.nr<=10 AND c.[EndDate] IS NULL;
UPDATE o SET o.[Value]=o.[Value]+'1' FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=o.[PatientId] WHERE p.nr<=10 AND o.[Code]='8302-2';
DELETE pr FROM dbo.[PROCEDURES] pr JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=pr.[PatientId] WHERE p.nr<=10 AND pr.[Code]='430193006';
COMMIT TRAN;
""",

    "Z4": """
BEGIN TRAN;
DELETE FROM dbo.[CLAIMS_TRANSACTIONS] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
DELETE FROM dbo.[CLAIMS] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
DELETE FROM dbo.[MEDICATIONS] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
DELETE FROM dbo.[PROCEDURES] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
DELETE FROM dbo.[OBSERVATIONS] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
DELETE FROM dbo.[CONDITIONS] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
DELETE FROM dbo.[ALLERGIES] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
DELETE FROM dbo.[ENCOUNTERS] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
DELETE FROM dbo.[PATIENTS] WHERE [PatientId]=(SELECT [PatientId] FROM dbo.[ztb_probka_pac] WHERE nr=1);
COMMIT TRAN;
""",
}


_RESTORE = {
    "C1": """DELETE FROM dbo.[PATIENTS] WHERE [PatientId]='00000000-0000-4000-8000-000000000001';""",
    "C2": """DELETE o FROM dbo.[OBSERVATIONS] o JOIN #ids_obs ids ON ids.NewId=o.[ObservationId];""",
    "C5": """DELETE ct FROM dbo.[CLAIMS_TRANSACTIONS] ct JOIN #ids_ct ids ON ids.NewId=ct.[ClaimTransactionId];""",
    "U1": """UPDATE pa SET pa.[Address]=k.[Address] FROM dbo.[PATIENTS] pa JOIN dbo.[ztb_kopia_pac] k ON k.[PatientId]=pa.[PatientId];""",
    "U2": """UPDATE o SET o.[Value]=k.[Value] FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_kopia_obs] k ON k.[ObservationId]=o.[ObservationId];""",
    "U5": """UPDATE ct SET ct.[Units]=k.[Units] FROM dbo.[CLAIMS_TRANSACTIONS] ct JOIN dbo.[ztb_kopia_ct] k ON k.[ClaimTransactionId]=ct.[ClaimTransactionId];""",
    "D1": """INSERT INTO dbo.[ALLERGIES] SELECT k.* FROM dbo.[ztb_kopia_alg] k WHERE NOT EXISTS ( SELECT 1 FROM dbo.[ALLERGIES] a WHERE a.[AllergiesId]=k.[AllergiesId]);""",
    "D2": """INSERT INTO dbo.[OBSERVATIONS] SELECT k.* FROM dbo.[ztb_kopia_obs] k WHERE NOT EXISTS ( SELECT 1 FROM dbo.[OBSERVATIONS] o WHERE o.[ObservationId]=k.[ObservationId]);""",
    "D5": """INSERT INTO dbo.[CLAIMS_TRANSACTIONS] SELECT k.* FROM dbo.[ztb_kopia_ct] k WHERE NOT EXISTS (SELECT 1 FROM dbo.[CLAIMS_TRANSACTIONS] ct WHERE ct.[ClaimTransactionId]=k.[ClaimTransactionId]);""",

    "Z1": """
BEGIN TRAN;
DELETE FROM dbo.[CLAIMS_TRANSACTIONS] WHERE [PatientId]='00000000-0000-4000-8000-000000000002';
DELETE FROM dbo.[CLAIMS] WHERE [PatientId]='00000000-0000-4000-8000-000000000002';
DELETE FROM dbo.[MEDICATIONS] WHERE [PatientId]='00000000-0000-4000-8000-000000000002';
DELETE FROM dbo.[PROCEDURES] WHERE [PatientId]='00000000-0000-4000-8000-000000000002';
DELETE FROM dbo.[CONDITIONS] WHERE [PatientId]='00000000-0000-4000-8000-000000000002';
DELETE FROM dbo.[OBSERVATIONS] WHERE [PatientId]='00000000-0000-4000-8000-000000000002';
DELETE FROM dbo.[ENCOUNTERS] WHERE [PatientId]='00000000-0000-4000-8000-000000000002';
DELETE FROM dbo.[PATIENTS] WHERE [PatientId]='00000000-0000-4000-8000-000000000002';
COMMIT TRAN;
""",

    "Z2": """
BEGIN TRAN;

DELETE ct FROM dbo.[CLAIMS_TRANSACTIONS] ct JOIN #ids_z2 ids ON ids.NewId=ct.[ClaimTransactionId];
UPDATE c SET c.[StatusP]=k.[StatusP],c.[OutstandingP]=k.[OutstandingP],c.[LastBilledDateP]=k.[LastBilledDateP] FROM dbo.[CLAIMS] c JOIN dbo.[ztb_kopia_z2_claims] k ON k.[ClaimId]=c.[ClaimId];
UPDATE e SET e.[Payer_Coverage]=k.[Payer_Coverage] FROM dbo.[ENCOUNTERS] e JOIN dbo.[ztb_kopia_z2_enc] k ON k.[EncounterId]=e.[EncounterId];

COMMIT TRAN;
""",

    "Z3": """
BEGIN TRAN;

UPDATE c SET c.[EndDate]=NULL FROM dbo.[CONDITIONS] c JOIN dbo.[ztb_kopia_z3_cond] k ON k.[ConditionId]=c.[ConditionId];
UPDATE o SET o.[Value]=k.[Value] FROM dbo.[OBSERVATIONS] o JOIN dbo.[ztb_kopia_z3_obs] k ON k.[ObservationId]=o.[ObservationId];
INSERT INTO dbo.[PROCEDURES] SELECT k.* FROM dbo.[ztb_kopia_z3_proc] k WHERE NOT EXISTS ( SELECT 1 FROM dbo.[PROCEDURES] pr WHERE pr.[ProcedureId]=k.[ProcedureId]);

COMMIT TRAN;
""",
}


_RESTORE.update({s: _RESTORE["C2"] for s in ("C3", "C4", "C6")})
_RESTORE.update({s: _RESTORE["U2"] for s in ("U3", "U4")})
_RESTORE.update({s: _RESTORE["D2"] for s in ("D3", "D4", "D6")})

_Z4_TABLES = (
    ("PATIENTS", "ztb_kopia_z4_pat", "PatientId"),("ENCOUNTERS", "ztb_kopia_z4_enc", "EncounterId"),("ALLERGIES", "ztb_kopia_z4_alg", "AllergiesId"),("CONDITIONS", "ztb_kopia_z4_cond", "ConditionId"),
    ("OBSERVATIONS", "ztb_kopia_z4_obs", "ObservationId"),("PROCEDURES", "ztb_kopia_z4_proc", "ProcedureId"),
    ("MEDICATIONS", "ztb_kopia_z4_med", "MedicationId"),
    ("CLAIMS", "ztb_kopia_z4_claims", "ClaimId"),
    ("CLAIMS_TRANSACTIONS", "ztb_kopia_z4_ct", "ClaimTransactionId"),
)

_RESTORE["Z4"] = ("BEGIN TRAN;\n"+"\n".join(f"""INSERT INTO dbo.[{table}] SELECT k.* FROM dbo.[{source}] k WHERE NOT EXISTS (SELECT 1 FROM dbo.[{table}] t WHERE t.[{pk}]=k.[{pk}]);""" for table, source, pk in _Z4_TABLES)+ "\nCOMMIT TRAN;")
_VALID = set(_SQL) | {f"{category}{i}" for category in "CRUD" for i in range(1, 7)}


def _prepare_uuid_ids(cur, code):
    if code in ("C2","C3", "C4","C6"):
        numbers=[int(r[0])for r in cur.execute("SELECT nr FROM dbo.[ztb_probka_obs] ORDER BY nr").fetchall()]
        if numbers != list(range(1, 1001)):raise ValueError("ztb_probka_obs musi miec 1000 obserwacji (nr=1..1000)")
        cur.execute("""CREATE TABLE #ids_obs (nr int PRIMARY KEY, NewId uniqueidentifier NOT NULL UNIQUE);""")
        cur.executemany("INSERT INTO #ids_obs (nr,NewId) VALUES (?,?)",[(nr,p_generate_uuid("benchmark:create-observations","ObservationId",nr-1,),)for nr in numbers])

    if code in ("C5", "Z2"):
        table = "#ids_ct" if code == "C5" else "#ids_z2"
        if code== "C5":
            sql= """SELECT [ClaimTransactionId] FROM dbo.[ztb_kopia_ct] ORDER BY CONVERT(char(36),[ClaimTransactionId]) COLLATE Latin1_General_100_BIN2;"""
            source= "benchmark:C5"
        else:
            sql="""SELECT ct.[ClaimTransactionId] FROM dbo.[CLAIMS_TRANSACTIONS] ct JOIN dbo.[ztb_probka_pac] p ON p.[PatientId]=ct.[PatientId]
            WHERE p.nr<=10 AND ct.[TransactionType]='CHARGE' ORDER BY CONVERT(char(36),ct.[ClaimTransactionId]) COLLATE Latin1_General_100_BIN2;"""
            source = "benchmark:Z2"

        ids=[str(r[0]) for r in cur.execute(sql).fetchall()]
        cur.execute(f"""CREATE TABLE {table} (SourceId uniqueidentifier PRIMARY KEY, NewId uniqueidentifier NOT NULL UNIQUE);""")
        if ids: cur.executemany(f"INSERT INTO {table} (SourceId,NewId) VALUES (?,?)",[(source_id,p_generate_uuid(source,"ClaimTransactionId",i,),) for i, source_id in enumerate(ids)],)

    if code == "Z1":
        cur.execute("""CREATE TABLE #ids_z1 (Entity varchar(40) NOT NULL,nr int NOT NULL, NewId uniqueidentifier NOT NULL UNIQUE, PRIMARY KEY (Entity,nr));""")
        rows = []

        for f, c in (("ObservationId",10),("ConditionId",2),("ProcedureId",1),("MedicationId",1),("ClaimTransactionId",3),):
            rows.extend((f,i+1,p_generate_uuid("benchmark:Z1", f, i),)for i in range(c))

        cur.executemany("INSERT INTO #ids_z1 VALUES (?,?,?)",rows,)
        response=cur.execute("SELECT COUNT_BIG(*) FROM dbo.[ztb_wzorzec]").fetchone()
        if response is None or response[0]!=1: raise ValueError("ztb_wzorzec musi zawierac dokladnie jeden wiersz")


def _scenario_sql(c_name):
    if c_name in ("C2","C3","C4", "C6","R2","R3","U2","U3","U4","D2","D3", "D4","D6",): return _obs_batch(c_name)
    return _SQL[c_name]


def _restore_sql(c_name):
    if c_name.startswith("R") or c_name== "U6": return None
    return _RESTORE[c_name]


def _consume_sql(cur, sql):
    cur.execute(sql)
    resp = 0
    while True:
        if cur.description is not None: resp+= len(cur.fetchall())
        if not cur.nextset(): break

    return resp


def idx_on():
    with pyodbc.connect(os.environ["SQLSERVER_CONNECTION"], autocommit=False) as conn:
        cur=conn.cursor()
        try:
            created = 0
            for t,c in SQLSERVER_IDXS:
                c_name= f"IX_{t}_{c}"
                c_exists= cur.execute("SELECT 1 FROM sys.indexes WHERE object_id=OBJECT_ID(?) AND name=?",f"dbo.{t}", c_name).fetchone()
                if c_exists is None:
                    cur.execute(f"CREATE NONCLUSTERED INDEX [{c_name}] ON dbo.[{t}] ([{c}])")
                    created += 1
            conn.commit()
            return created
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def idx_off():
    with pyodbc.connect(os.environ["SQLSERVER_CONNECTION"], autocommit=False) as conn:
        cur=conn.cursor()
        try:
            for t, c in SQLSERVER_IDXS:
                c_name = f"IX_{t}_{c}"
                cur.execute(f"DROP INDEX IF EXISTS [{c_name}] ON dbo.[{t}]")
            conn.commit()
            return len(SQLSERVER_IDXS)
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def run_scenario(scenario:str, action: str="both"):
    code=scenario.strip().upper()
    if code not in _VALID:raise ValueError(f"unknown: {code}")
    if action not in ("run","restore", "both"): raise ValueError("action must be run, restore or both")

    conn = pyodbc.connect(os.environ["SQLSERVER_CONNECTION"],autocommit=True,)
    try:
        cur = conn.cursor()
        try:
            cur.execute("SET NOCOUNT ON; SET XACT_ABORT ON;")
            _prepare_uuid_ids(cur, code)
            returned = 0
            if action in ("run", "both"):returned = _consume_sql(cur,_scenario_sql(code))
            if action in ("restore", "both"):
                sql= _restore_sql(code)
                if sql is not None:_consume_sql(cur, sql)
            return {"scenario": code,"action": action,"returned_rows": returned}

        except Exception:
            try:
                cur.execute("IF @@TRANCOUNT > 0 ROLLBACK TRAN;")
            except pyodbc.Error: pass
            raise
        finally:
            cur.close()

    finally:
        conn.close()
