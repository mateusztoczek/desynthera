import os
import uuid
from datetime import datetime
from bson.decimal128 import Decimal128
from pymongo import MongoClient
from etl.transformation import p_generate_uuid


COLLECTIONS=("PATIENTS", "ORGANIZATIONS", "PROVIDERS", "PAYERS", "ENCOUNTERS", "ALLERGIES", "CONDITIONS",
    "OBSERVATIONS", "PROCEDURES", "MEDICATIONS", "CLAIMS", "CLAIMS_TRANSACTIONS"
)

MONGODB_SAMPLES=("ztb_probka_pac", "ztb_probka_obs", "ztb_kopia_obs", "ztb_kopia_ct", "ztb_kopia_pac", "ztb_kopia_alg", "ztb_wzorzec",
    "ztb_kopia_z2_claims", "ztb_kopia_z2_enc", "ztb_kopia_z3_cond", "ztb_kopia_z3_proc", "ztb_kopia_z3_obs", "ztb_kopia_z4_pat",
    "ztb_kopia_z4_enc", "ztb_kopia_z4_alg", "ztb_kopia_z4_cond", "ztb_kopia_z4_obs", "ztb_kopia_z4_proc", "ztb_kopia_z4_med",
    "ztb_kopia_z4_claims", "ztb_kopia_z4_ct"
)

MONGODB_IDXS=(("ENCOUNTERS","PatientId"), ("ALLERGIES","PatientId"), ("ALLERGIES","EncounterId"), ("CONDITIONS","PatientId"), ("CONDITIONS","EncounterId"),
    ("OBSERVATIONS","PatientId"), ("OBSERVATIONS","EncounterId"), ("OBSERVATIONS","Code"), ("PROCEDURES","PatientId"), ("PROCEDURES","EncounterId"),
    ("MEDICATIONS","PatientId"), ("MEDICATIONS","EncounterId"), ("CLAIMS","PatientId"), ("CLAIMS","EncounterId"), ("CLAIMS_TRANSACTIONS","ClaimId"),
    ("CLAIMS_TRANSACTIONS","PatientId"), ("CLAIMS_TRANSACTIONS","EncounterId")
)

D99=datetime(2099,1,1)
P2=uuid.UUID("00000000-0000-4000-8000-000000000002")
E2=uuid.UUID("00000000-0000-4000-8000-000000000102")
CL2=uuid.UUID("00000000-0000-4000-8000-000000000202")
P1=uuid.UUID("00000000-0000-4000-8000-000000000001")
CONCAT_VALUE=[{"$set":{"Value":{"$concat":["$Value","1"]}}}]
NUMERIC=["decimal","int","long","double"]


def dec(v): return Decimal128(str(v))


def connect():
    client=MongoClient(os.environ["MONGODB_CONNECTION"], uuidRepresentation="standard")
    return client, client[os.environ.get("MONGODB_DB","ztb")]


def _tx(client, fn):
    with client.start_session() as session:
        return session.with_transaction(fn)


def _merge(db, source, target):
    list(db[source].aggregate([{"$merge":{"into":target,"on":"_id","whenMatched":[{"$replaceWith":"$$new"}],"whenNotMatched":"insert"}}]))


def _insert(db, name, docs):
    if docs: db[name].insert_many(docs, ordered=False)


def fix_observation(observation_id:str, next_val:str):
    client,db=connect()
    try:
        oid=uuid.UUID(observation_id)
        def body(s):
            res=db["OBSERVATIONS"].update_one({"_id":oid},{"$set":{"Value":next_val}},session=s)
            if res.matched_count!=1: raise ValueError("Uncorrect numer of rows changed")
            return db["OBSERVATIONS"].find_one({"_id":oid},session=s)["Value"]
        return _tx(client,body)
    finally:
        client.close()


def remove_medication(withdrawn_code:str, n_code:str, n_descr:str, n_base_cost:float, eff_date:str)->int:
    if withdrawn_code==n_code: raise ValueError("Withdrawn code is the same as the new one")
    effective_date=datetime.fromisoformat(eff_date)
    base_cost=dec(n_base_cost)
    if base_cost.to_decimal()<0: raise ValueError("Base count cant be negative")
    client,db=connect()
    try:
        def body(s):
            affected=list(db["MEDICATIONS"].find({"Code":withdrawn_code,"StartDate":{"$lte":effective_date},"$or":[{"EndDate":None},{"EndDate":{"$gt":effective_date}}]},session=s))
            if not affected: raise ValueError("No active medications found")
            for m in affected:
                res=db["MEDICATIONS"].update_one({"_id":m["_id"]},{"$set":{"EndDate":effective_date}},session=s)
                if res.matched_count!=1: raise ValueError("One updated expected")
                new_id=uuid.uuid5(uuid.NAMESPACE_URL,f"{m['_id']}:{n_code}:{eff_date}")
                doc={"_id":new_id,"PatientId":m["PatientId"],"EncounterId":m["EncounterId"],"PayerId":m["PayerId"],"StartDate":effective_date,"Code":n_code,"Description":n_descr,
                    "Base_Cost":base_cost,"Payer_Coverage":dec(0),"Dispenses":1,"TotalCost":base_cost}
                for f in ("ReasonCode","ReasonDescription"):
                    if f in m: doc[f]=m[f]
                db["MEDICATIONS"].insert_one(doc,session=s)
            return len(affected)
        return _tx(client,body)
    finally:
        client.close()


def register_patient_death(patient_id:str, died_date:str)->int:
    died_dt=datetime.fromisoformat(died_date)
    pid=uuid.UUID(patient_id)
    client,db=connect()
    try:
        def body(s):
            patient=db["PATIENTS"].find_one({"_id":pid},session=s)
            if patient is None: raise ValueError("No patient")
            if patient.get("DeathDate") is not None: raise ValueError("Patient already DEAD")
            res=db["PATIENTS"].update_one({"_id":pid},{"$set":{"DeathDate":died_dt}},session=s)
            if res.matched_count!=1: raise ValueError("Expected one updated patient")
            meds=db["MEDICATIONS"].update_many({"PatientId":pid,"StartDate":{"$lte":died_dt},"$or":[{"EndDate":None},{"EndDate":{"$gt":died_dt}}]},{"$set":{"EndDate":died_dt}},session=s)
            return meds.matched_count
        return _tx(client,body)
    finally:
        client.close()


def register_new_allergy(patient_id:str, encounter_id:str, a_code:str, a_descr:str, a_eff_date:str, a_codes:list[str], a_system:str="Unknown")->int:
    a_eff_dt=datetime.fromisoformat(a_eff_date)
    pid=uuid.UUID(patient_id)
    eid=uuid.UUID(encounter_id)
    client,db=connect()
    try:
        def body(s):
            if db["PATIENTS"].find_one({"_id":pid},{"_id":1},session=s) is None: raise ValueError("No patient")
            encounter=db["ENCOUNTERS"].find_one({"_id":eid},session=s)
            if encounter is None: raise ValueError("No registered encounter")
            if encounter["PatientId"]!=pid: raise ValueError("Encounter is aligned to another patient")
            existing=db["ALLERGIES"].find_one({"PatientId":pid,"Code":a_code,"StartDate":{"$lte":a_eff_dt},"$or":[{"EndDate":None},{"EndDate":{"$gt":a_eff_dt}}]},session=s)
            if existing is not None: raise ValueError("Allergy already registered")
            new_id=uuid.uuid5(uuid.NAMESPACE_URL,f"{patient_id}:{encounter_id}:{a_code}:{a_eff_date}")
            db["ALLERGIES"].insert_one({"_id":new_id,"PatientId":pid,"EncounterId":eid,"StartDate":a_eff_dt,"Code":a_code,"System":a_system,"Description":a_descr},session=s)
            closed=0
            if a_codes:
                res=db["MEDICATIONS"].update_many({"PatientId":pid,"StartDate":{"$lte":a_eff_dt},"$or":[{"EndDate":None},{"EndDate":{"$gt":a_eff_dt}}],"Code":{"$in":list(a_codes)}},{"$set":{"EndDate":a_eff_dt}},session=s)
                closed=res.matched_count
            return closed
        return _tx(client,body)
    finally:
        client.close()


def idx_on():
    client,db=connect()
    try:
        created=0
        for t,c in MONGODB_IDXS:
            name=f"IX_{t}_{c}"
            if name not in db[t].index_information():
                db[t].create_index([(c,1)],name=name)
                created+=1
        return created
    finally:
        client.close()


def idx_off():
    client,db=connect()
    try:
        for t,c in MONGODB_IDXS:
            name=f"IX_{t}_{c}"
            if name in db[t].index_information(): db[t].drop_index(name)
        return len(MONGODB_IDXS)
    finally:
        client.close()


def prepare_samples():
    client,db=connect()
    try:
        for name in MONGODB_SAMPLES: db.drop_collection(name)

        n_pac=(db["PATIENTS"].count_documents({})+9)//10
        pids=[d["_id"] for d in db["PATIENTS"].find({},{"_id":1}).sort("_id",1).limit(n_pac)]
        _insert(db,"ztb_probka_pac",[{"_id":i+1,"PatientId":p} for i,p in enumerate(pids)])
        db["ztb_probka_pac"].create_index("PatientId",unique=True)

        oids=[d["_id"] for d in db["OBSERVATIONS"].find({"Type":"numeric"},{"_id":1}).sort("_id",1).limit(1000)]
        _insert(db,"ztb_probka_obs",[{"_id":i+1,"ObservationId":o} for i,o in enumerate(oids)])
        db["ztb_probka_obs"].create_index("ObservationId",unique=True)
        _insert(db,"ztb_kopia_obs",list(db["OBSERVATIONS"].find({"_id":{"$in":oids}})))
        _insert(db,"ztb_kopia_ct",list(db["CLAIMS_TRANSACTIONS"].find({"PatientId":{"$in":pids}})))
        _insert(db,"ztb_kopia_pac",list(db["PATIENTS"].find({"_id":pids[0]})))
        _insert(db,"ztb_kopia_alg",list(db["ALLERGIES"].find().sort("_id",1).limit(1)))
        wz=db["ENCOUNTERS"].find_one({"PatientId":pids[0]},{"OrganizationId":1,"ProviderId":1,"PayerId":1},sort=[("_id",1)])
        _insert(db,"ztb_wzorzec",[wz] if wz else [])

        z_copies=(("ztb_kopia_z2_claims","CLAIMS",pids[:10],{}),("ztb_kopia_z2_enc","ENCOUNTERS",pids[:10],{}),("ztb_kopia_z3_cond","CONDITIONS",pids[:10],{"EndDate":None}),
            ("ztb_kopia_z3_proc","PROCEDURES",pids[:10],{"Code":"430193006"}),("ztb_kopia_z3_obs","OBSERVATIONS",pids[:10],{"Code":"8302-2"}),
            ("ztb_kopia_z4_pat","PATIENTS",pids[:1],{}),("ztb_kopia_z4_enc","ENCOUNTERS",pids[:1],{}),("ztb_kopia_z4_alg","ALLERGIES",pids[:1],{}),
            ("ztb_kopia_z4_cond","CONDITIONS",pids[:1],{}),("ztb_kopia_z4_obs","OBSERVATIONS",pids[:1],{}),("ztb_kopia_z4_proc","PROCEDURES",pids[:1],{}),
            ("ztb_kopia_z4_med","MEDICATIONS",pids[:1],{}),("ztb_kopia_z4_claims","CLAIMS",pids[:1],{}),("ztb_kopia_z4_ct","CLAIMS_TRANSACTIONS",pids[:1],{})
        )
        for dest,coll,ids,extra in z_copies:
            filt={"_id":{"$in":ids}} if coll=="PATIENTS" else {"PatientId":{"$in":ids},**extra}
            _insert(db,dest,list(db[coll].find(filt)))

        return {"probka_pac":len(pids),"probka_obs":len(oids),"kopia_ct":db["ztb_kopia_ct"].count_documents({})}
    finally:
        client.close()


def _sample_ids(db):
    pids=[d["PatientId"] for d in db["ztb_probka_pac"].find({},{"PatientId":1}).sort("_id",1)]
    oids=[d["ObservationId"] for d in db["ztb_probka_obs"].find({},{"ObservationId":1}).sort("_id",1)]
    return pids,oids


def _batches(ids, count):
    size=len(ids)//count
    return [ids[i*size:(i+1)*size] for i in range(count)]


def prepare_context(db, code):
    pids,oids=_sample_ids(db)
    ctx={"pids":pids,"oids":oids}
    if code in ("C2","C3","C4","C6"):
        kopia={d["_id"]:d for d in db["ztb_kopia_obs"].find()}
        docs=[]
        for i,o in enumerate(oids):
            d=dict(kopia[o])
            d["_id"]=uuid.UUID(p_generate_uuid("benchmark:create-observations","ObservationId",i))
            d["ObservationDate"]=D99
            docs.append(d)
        ctx["new"]=docs
    if code=="C5":
        docs=[]
        for i,k in enumerate(db["ztb_kopia_ct"].find().sort("_id",1)):
            k["_id"]=uuid.UUID(p_generate_uuid("benchmark:C5","ClaimTransactionId",i))
            k["FromDate"]=D99
            docs.append(k)
        ctx["new"]=docs
    if code=="Z2":
        docs=[]
        charges=db["CLAIMS_TRANSACTIONS"].find({"PatientId":{"$in":pids[:10]},"TransactionType":"CHARGE"}).sort("_id",1)
        for i,ct in enumerate(charges):
            d={"_id":uuid.UUID(p_generate_uuid("benchmark:Z2","ClaimTransactionId",i)),"TransactionType":"PAYMENT","Method":"ECHECK","FromDate":D99,"ToDate":D99,
                "Adjustments":dec(0),"Transfers":dec(0),"Outstanding":dec(0),"Notes":"Z2 doplata"}
            for f in ("ClaimId","PatientId","EncounterId","OrganizationId","ProviderId","ChargeId","ProcedureCode","Units","UnitAmount","DiagnosisRef1"):
                if f in ct: d[f]=ct[f]
            if "Amount" in ct: d["Payments"]=ct["Amount"]
            docs.append(d)
        ctx["new"]=docs
    if code=="Z1":
        wz=db["ztb_wzorzec"].find_one()
        kopia={d["_id"]:d for d in db["ztb_kopia_obs"].find()}
        ctx["z1"]=_z1_docs(wz,[kopia[o] for o in oids[:10]])
    return ctx


def _z1_docs(wz, obs):
    def nid(field,i): return uuid.UUID(p_generate_uuid("benchmark:Z1",field,i))
    t=lambda h,m=0: datetime(2099,1,1,h,m)
    ref={"PatientId":P2,"EncounterId":E2}
    docs={
        "PATIENTS":[{"_id":P2,"BirthDate":datetime(1985,5,5),"SSN":"999-00-0002","FirstName":"Anna","LastName":"Przyjeta","MaritalStatus":"M","Race":"white","Gender":"F","Address":"ul. Szpitalna 2","City":"Krakow"}],
        "ENCOUNTERS":[{"_id":E2,"PatientId":P2,"StartDate":t(8),"EndDate":t(8,30),"OrganizationId":wz["OrganizationId"],"ProviderId":wz["ProviderId"],"PayerId":wz["PayerId"],"Code":"185349003",
            "Description":"Encounter for check up (procedure)","EncounterClass":"ambulatory","Base_Encounter_Cost":dec("136.80"),"Total_Claim_Cost":dec("136.80"),"Payer_Coverage":dec(0)}],
        "OBSERVATIONS":[{**k,"_id":nid("ObservationId",i),**ref,"ObservationDate":t(8,10)} for i,k in enumerate(obs)],
        "CONDITIONS":[{"_id":nid("ConditionId",i),**ref,"StartDate":D99,"System":"SNOMED-CT","Code":c,"Description":d} for i,(c,d) in enumerate((("59621000","Essential hypertension (disorder)"),("44054006","Diabetes mellitus type 2 (disorder)")))],
        "PROCEDURES":[{"_id":nid("ProcedureId",0),**ref,"StartDate":t(8,15),"EndDate":t(8,20),"System":"SNOMED-CT","Code":"430193006","Description":"Medication reconciliation (procedure)","Base_Cost":dec("463.04")}],
        "MEDICATIONS":[{"_id":nid("MedicationId",0),**ref,"PayerId":wz["PayerId"],"StartDate":t(8,25),"Code":"314076","Description":"lisinopril 10 MG Oral Tablet","Base_Cost":dec("12.50"),
            "Payer_Coverage":dec(0),"Dispenses":1,"TotalCost":dec("12.50"),"ReasonCode":"59621000","ReasonDescription":"Essential hypertension (disorder)"}],
        "CLAIMS":[{"_id":CL2,"PatientId":P2,"ProviderId":wz["ProviderId"],"EncounterId":E2,"PrimaryPayerId":wz["PayerId"],"CurrentIllnessDate":t(8),"ServiceDate":t(8),"Diagnosis1":"59621000","Diagnosis2":"44054006",
            "Status1":"BILLED","StatusP":"BILLED","Outstanding1":dec("612.34"),"OutstandingP":dec("612.34"),"LastBilledDate1":t(8,30),"LastBilledDateP":t(8,30)}],
        "CLAIMS_TRANSACTIONS":[{"_id":nid("ClaimTransactionId",i),"ClaimId":CL2,"PatientId":P2,"EncounterId":E2,"OrganizationId":wz["OrganizationId"],"ProviderId":wz["ProviderId"],"ChargeId":i+1,
            "TransactionType":"CHARGE","Amount":dec(a),"FromDate":t(8),"ToDate":t(8,30),"ProcedureCode":k,"Units":dec(1),"UnitAmount":dec(a),"DiagnosisRef1":1,"Payments":dec(0),"Adjustments":dec(0),
            "Transfers":dec(0),"Outstanding":dec(a),"Notes":n} for i,(a,k,n) in enumerate((("136.80","185349003","Encounter for check up (procedure)"),("463.04","430193006","Medication reconciliation (procedure)"),("12.50","314076","lisinopril 10 MG Oral Tablet")))],
    }
    return docs


def _c1(db,client,ctx):
    db["PATIENTS"].insert_one({"_id":P1,"BirthDate":datetime(1990,1,1),"SSN":"999-00-0001","FirstName":"Jan","LastName":"Testowy","MaritalStatus":"S","Race":"white","Gender":"M","Address":"ul. Testowa 1","City":"Krakow"})


def _c1_restore(db,client,ctx):
    db["PATIENTS"].delete_one({"_id":P1})


def _insert_each(db,client,ctx):
    for d in ctx["new"]: db["OBSERVATIONS"].insert_one(d)


def _insert_batches(db,client,ctx):
    for b in _batches(ctx["new"],10): db["OBSERVATIONS"].insert_many(b)


def _insert_all(db,client,ctx):
    db["OBSERVATIONS"].insert_many(ctx["new"])


def _insert_one_tx(db,client,ctx):
    def body(s):
        for d in ctx["new"]: db["OBSERVATIONS"].insert_one(d,session=s)
    _tx(client,body)


def _c5(db,client,ctx):
    db["CLAIMS_TRANSACTIONS"].insert_many(ctx["new"])


def _remove_new(coll):
    def restore(db,client,ctx):
        db[coll].delete_many({"_id":{"$in":[d["_id"] for d in ctx["new"]]}})
    return restore


def _r1(db,client,ctx):
    return len(list(db["PATIENTS"].find({"_id":ctx["pids"][0]})))


def _r2(db,client,ctx):
    return sum(db["OBSERVATIONS"].find_one({"_id":o}) is not None for o in ctx["oids"])


def _r3(db,client,ctx):
    total=0
    for b in _batches(ctx["oids"],10):
        res=list(db["OBSERVATIONS"].aggregate([{"$match":{"_id":{"$in":b}}},{"$group":{"_id":None,"s":{"$sum":{"$strLenCP":"$Value"}}}}]))
        total+=res[0]["s"] if res else 0
    return total


def _r4(db,client,ctx):
    return len(list(db["OBSERVATIONS"].find({"_id":{"$in":ctx["oids"]}})))


def _r5(db,client,ctx):
    group={"_id":"$TransactionType","liczba":{"$sum":1},"kwota":{"$sum":"$Amount"},"platnosci":{"$sum":"$Payments"},"zaleglosci":{"$sum":"$Outstanding"}}
    return len(list(db["CLAIMS_TRANSACTIONS"].aggregate([{"$match":{"PatientId":{"$in":ctx["pids"]}}},{"$group":group},{"$sort":{"_id":1}}])))


def _r6(db,client,ctx):
    pac=ctx["pids"][:10]
    count_by_enc=lambda coll:{d["_id"]:d["n"] for d in db[coll].aggregate([{"$match":{"PatientId":{"$in":pac}}},{"$group":{"_id":"$EncounterId","n":{"$sum":1}}}])}
    obs,cond=count_by_enc("OBSERVATIONS"),count_by_enc("CONDITIONS")
    claim_enc={d["_id"]:d["EncounterId"] for d in db["CLAIMS"].find({"PatientId":{"$in":pac}},{"EncounterId":1}) if "EncounterId" in d}
    suma_ct={d["_id"]:d["kwota"] for d in db["CLAIMS_TRANSACTIONS"].aggregate([{"$match":{"PatientId":{"$in":pac}}},{"$group":{"_id":"$ClaimId","kwota":{"$sum":"$Amount"}}}])}
    koszt={}
    for claim_id,kwota in suma_ct.items():
        enc=claim_enc.get(claim_id)
        if enc is not None: koszt[enc]=koszt.get(enc,0)+(kwota.to_decimal() if isinstance(kwota,Decimal128) else kwota)
    patients={d["_id"]:d for d in db["PATIENTS"].find({"_id":{"$in":pac}})}
    rows=[]
    for e in db["ENCOUNTERS"].find({"PatientId":{"$in":pac}}):
        p=patients[e["PatientId"]]
        rows.append((p["_id"],p["LastName"],e["StartDate"],e.get("Description"),obs.get(e["_id"],0),cond.get(e["_id"],0),koszt.get(e["_id"])))
    rows.sort(key=lambda r:(r[0],r[2]))
    return len(rows)


def _u1(db,client,ctx):
    db["PATIENTS"].update_one({"_id":ctx["pids"][0]},[{"$set":{"Address":{"$concat":["$Address"," /m. 1"]}}}])


def _u2(db,client,ctx):
    for o in ctx["oids"]: db["OBSERVATIONS"].update_one({"_id":o},CONCAT_VALUE)


def _u3(db,client,ctx):
    for b in _batches(ctx["oids"],10): db["OBSERVATIONS"].update_many({"_id":{"$in":b}},CONCAT_VALUE)


def _u4(db,client,ctx):
    db["OBSERVATIONS"].update_many({"_id":{"$in":ctx["oids"]}},CONCAT_VALUE)


def _u5(db,client,ctx):
    units={"$cond":[{"$in":[{"$type":"$Units"},NUMERIC]},{"$add":["$Units",1]},"$$REMOVE"]}
    db["CLAIMS_TRANSACTIONS"].update_many({"PatientId":{"$in":ctx["pids"]}},[{"$set":{"Units":units}}])


def _u6(db,client,ctx):
    db["OBSERVATIONS"].update_many({"_id":{"$in":ctx["oids"]}},[{"$set":{"Value":"$Value"}}])


def _d1(db,client,ctx):
    db["ALLERGIES"].delete_one({"_id":db["ztb_kopia_alg"].find_one()["_id"]})


def _d2(db,client,ctx):
    for o in ctx["oids"]: db["OBSERVATIONS"].delete_one({"_id":o})


def _d3(db,client,ctx):
    for b in _batches(ctx["oids"],10): db["OBSERVATIONS"].delete_many({"_id":{"$in":b}})


def _d4(db,client,ctx):
    db["OBSERVATIONS"].delete_many({"_id":{"$in":ctx["oids"]}})


def _d5(db,client,ctx):
    db["CLAIMS_TRANSACTIONS"].delete_many({"PatientId":{"$in":ctx["pids"]}})


def _d6(db,client,ctx):
    def body(s):
        for o in ctx["oids"]: db["OBSERVATIONS"].delete_one({"_id":o},session=s)
    _tx(client,body)


def _z1(db,client,ctx):
    def body(s):
        for coll,docs in ctx["z1"].items(): db[coll].insert_many(docs,session=s)
    _tx(client,body)


def _z1_restore(db,client,ctx):
    for coll in reversed(tuple(ctx["z1"])):
        if coll=="PATIENTS": db[coll].delete_one({"_id":P2})
        else: db[coll].delete_many({"PatientId":P2})


def _z2(db,client,ctx):
    def body(s):
        if ctx["new"]: db["CLAIMS_TRANSACTIONS"].insert_many(ctx["new"],session=s)
        pac={"PatientId":{"$in":ctx["pids"][:10]}}
        db["CLAIMS"].update_many(pac,{"$set":{"StatusP":"CLOSED","OutstandingP":dec(0),"LastBilledDateP":D99}},session=s)
        db["ENCOUNTERS"].update_many(pac,[{"$set":{"Payer_Coverage":"$Total_Claim_Cost"}}],session=s)
    _tx(client,body)


def _z2_restore(db,client,ctx):
    db["CLAIMS_TRANSACTIONS"].delete_many({"_id":{"$in":[d["_id"] for d in ctx["new"]]}})
    _merge(db,"ztb_kopia_z2_claims","CLAIMS")
    _merge(db,"ztb_kopia_z2_enc","ENCOUNTERS")


def _z3(db,client,ctx):
    pac={"PatientId":{"$in":ctx["pids"][:10]}}
    def body(s):
        db["CONDITIONS"].update_many({**pac,"EndDate":None},{"$set":{"EndDate":D99}},session=s)
        db["OBSERVATIONS"].update_many({**pac,"Code":"8302-2"},CONCAT_VALUE,session=s)
        db["PROCEDURES"].delete_many({**pac,"Code":"430193006"},session=s)
    _tx(client,body)


def _z3_restore(db,client,ctx):
    _merge(db,"ztb_kopia_z3_cond","CONDITIONS")
    _merge(db,"ztb_kopia_z3_obs","OBSERVATIONS")
    _merge(db,"ztb_kopia_z3_proc","PROCEDURES")


Z4_COLLECTIONS=(("CLAIMS_TRANSACTIONS","ztb_kopia_z4_ct"),("CLAIMS","ztb_kopia_z4_claims"),("MEDICATIONS","ztb_kopia_z4_med"),("PROCEDURES","ztb_kopia_z4_proc"),
    ("OBSERVATIONS","ztb_kopia_z4_obs"),("CONDITIONS","ztb_kopia_z4_cond"),("ALLERGIES","ztb_kopia_z4_alg"),("ENCOUNTERS","ztb_kopia_z4_enc"),("PATIENTS","ztb_kopia_z4_pat")
)


def _z4(db,client,ctx):
    pid=ctx["pids"][0]
    def body(s):
        for coll,_ in Z4_COLLECTIONS:
            db[coll].delete_many({"_id":pid} if coll=="PATIENTS" else {"PatientId":pid},session=s)
    _tx(client,body)


def _z4_restore(db,client,ctx):
    for coll,source in reversed(Z4_COLLECTIONS): _merge(db,source,coll)


def _restore_from(source,target):
    return lambda db,client,ctx:_merge(db,source,target)


SCENARIOS={
    "C1":(_c1,_c1_restore),
    "C2":(_insert_each,_remove_new("OBSERVATIONS")),
    "C3":(_insert_batches,_remove_new("OBSERVATIONS")),
    "C4":(_insert_all,_remove_new("OBSERVATIONS")),
    "C5":(_c5,_remove_new("CLAIMS_TRANSACTIONS")),
    "C6":(_insert_one_tx,_remove_new("OBSERVATIONS")),
    "R1":(_r1,None),"R2":(_r2,None),"R3":(_r3,None),"R4":(_r4,None),"R5":(_r5,None),"R6":(_r6,None),
    "U1":(_u1,_restore_from("ztb_kopia_pac","PATIENTS")),
    "U2":(_u2,_restore_from("ztb_kopia_obs","OBSERVATIONS")),
    "U3":(_u3,_restore_from("ztb_kopia_obs","OBSERVATIONS")),
    "U4":(_u4,_restore_from("ztb_kopia_obs","OBSERVATIONS")),
    "U5":(_u5,_restore_from("ztb_kopia_ct","CLAIMS_TRANSACTIONS")),
    "U6":(_u6,None),
    "D1":(_d1,_restore_from("ztb_kopia_alg","ALLERGIES")),
    "D2":(_d2,_restore_from("ztb_kopia_obs","OBSERVATIONS")),
    "D3":(_d3,_restore_from("ztb_kopia_obs","OBSERVATIONS")),
    "D4":(_d4,_restore_from("ztb_kopia_obs","OBSERVATIONS")),
    "D5":(_d5,_restore_from("ztb_kopia_ct","CLAIMS_TRANSACTIONS")),
    "D6":(_d6,_restore_from("ztb_kopia_obs","OBSERVATIONS")),
    "Z1":(_z1,_z1_restore),"Z2":(_z2,_z2_restore),"Z3":(_z3,_z3_restore),"Z4":(_z4,_z4_restore),
}
VALID=tuple(SCENARIOS)


def execute(db, client, code, ctx):
    return SCENARIOS[code][0](db,client,ctx)


def restore(db, client, code, ctx):
    fn=SCENARIOS[code][1]
    if fn is not None: fn(db,client,ctx)


def run_scenario(scenario:str, action:str="both"):
    code=scenario.strip().upper()
    if code not in SCENARIOS: raise ValueError(f"unknown: {code}")
    if action not in ("run","restore","both"): raise ValueError("action must be run, restore or both")
    client,db=connect()
    try:
        ctx=prepare_context(db,code)
        returned=0
        if action in ("run","both"): returned=execute(db,client,code,ctx) or 0
        if action in ("restore","both"): restore(db,client,code,ctx)
        return {"scenario":code,"action":action,"returned_rows":returned}
    finally:
        client.close()
