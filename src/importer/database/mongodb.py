import os
import uuid
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
import pyarrow.parquet as pq
from bson.decimal128 import Decimal128
from pymongo import MongoClient
from etl.schema import T_SCHEMA


T_TABLES=("patients", "organizations", "payers", "providers", "encounters", 
        "allergies", "conditions","observations", "procedures", "medications","claims","claims_transactions"
)


def _to_uuid(v): return uuid.UUID(v)
def _to_date(v): return datetime.combine(v, time()) if isinstance(v, date) and not isinstance(v, datetime) else v
def _to_decimal(v): return Decimal128(v) if isinstance(v, Decimal) else v

CONVERTERS={"uuid":_to_uuid,"date":_to_date,"decimal":_to_decimal,"decimal3":_to_decimal}


def _plan(t: str):
    t_map=T_SCHEMA[t]
    types={c["target_name"]:c["type"] for c in t_map["columns"].values()}
    generated=t_map.get("generated_id")
    if generated: types[generated["target_name"]]="uuid"
    return {name:CONVERTERS[ty] for name,ty in types.items() if ty in CONVERTERS}, t_map["primary_key"]


def _document(record: dict, convs: dict, pk: str)->dict:
    doc={}
    for name,value in record.items():
        if value is None: continue
        doc["_id" if name==pk else name]=convs[name](value) if name in convs else value
    return doc


def load(input_dir: Path, b_size: int=1000)->None:
    if not input_dir.is_dir(): raise FileNotFoundError(input_dir)
    if b_size<=0: raise ValueError("Batch size too small")
    conn_str=os.environ.get("MONGODB_CONNECTION")
    if not conn_str: raise ValueError("MONGODB connection not configured")

    for t in T_TABLES:
        path=input_dir/f"{t}.parquet"
        if not path.is_file(): raise FileNotFoundError(path)

    client=MongoClient(conn_str, uuidRepresentation="standard")
    try:
        db=client[os.environ.get("MONGODB_DB","ztb")]
        for t in T_TABLES:
            convs,pk=_plan(t)
            parquet=pq.ParquetFile(input_dir/f"{t}.parquet")
            try:
                coll=db[t.upper()]
                rows_done=0
                for batch in parquet.iter_batches(batch_size=b_size):
                    docs=[_document(record,convs,pk) for record in batch.to_pylist()]
                    if not docs: continue
                    coll.insert_many(docs, ordered=False)
                    rows_done+=len(docs)
                    if rows_done %10000==0: print(f"{t}: {rows_done} rows parsed", flush=True)
                print(f"{t}: all {rows_done} rows parsed")
            finally:
                parquet.close()
    finally:
        client.close()
