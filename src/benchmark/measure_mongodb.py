import csv
import os
import time
from bson.codec_options import CodecOptions
from bson.raw_bson import RawBSONDocument
from benchmark.database import mongodb as bck

NAGLOWEK = ['scenariusz', 'proba', 'czas_ms', 'oplog_bajty', 'oplog_wpisy', 'dziennik_bajty', 'dziennik_zapisy',
            'delta_rozmiar_dane_bajty', 'delta_rozmiar_indeksy_bajty', 'delta_wolne_bajty',
            'oplog_przywrocenia_bajty', 'dziennik_przywrocenia_bajty', 'logika_ok']

FUNKCJE = ('fix_observation', 'remove_medication', 'register_patient_death', 'register_new_allergy')

SUMA_LOGICZNA = [{"$group": {"_id": None, "n": {"$sum": 1},
                             "h": {"$sum": {"$mod": [{"$toHashedIndexKey": "$$ROOT"}, 1000000007]}}}}]


def oplog(client):
    return client["local"]["oplog.rs"].with_options(codec_options=CodecOptions(document_class=RawBSONDocument))


def stan(client, db):
    log = client.admin.command("serverStatus").get("wiredTiger", {}).get("log", {})
    ts = oplog(client).find_one({}, {"ts": 1}, sort=[("$natural", -1)])["ts"]
    client.admin.command('fsync')
    dane = indeksy = wolne = 0
    for name in bck.COLLECTIONS:
        st = db.command("collStats", name)
        dane += st.get("storageSize", 0)
        indeksy += st.get("totalIndexSize", 0)
        wolne += st.get("freeStorageSize", 0)
    return {'ts': ts, 'dziennik': log.get("log bytes written", 0), 'zapisy': log.get("log write operations", 0),
            'dane': dane, 'indeksy': indeksy, 'wolne': wolne}


def oplog_zakres(client, a, b):
    bajty = wpisy = 0
    for d in oplog(client).find({"ts": {"$gt": a['ts'], "$lte": b['ts']}, "op": {"$ne": "n"}}):
        bajty += len(d.raw)
        wpisy += 1
    return bajty, wpisy


def suma(db):
    wynik = {}
    for name in bck.COLLECTIONS:
        r = list(db[name].aggregate(SUMA_LOGICZNA, allowDiskUse=True))
        wynik[name] = (r[0]["n"], r[0]["h"]) if r else (0, 0)
    return wynik


def wiersz(client, sid, proba, ms, s0, s1, s2, ok):
    przyw_oplog, przyw_dziennik = '', ''
    if s2 is not None:
        przyw_oplog, przyw_dziennik = oplog_zakres(client, s1, s2)[0], s2['dziennik'] - s1['dziennik']
    oplog_bajty, oplog_wpisy = oplog_zakres(client, s0, s1)
    return [sid, proba, round(ms, 1), oplog_bajty, oplog_wpisy, s1['dziennik'] - s0['dziennik'],
            s1['zapisy'] - s0['zapisy'], s1['dane'] - s0['dane'], s1['indeksy'] - s0['indeksy'],
            s1['wolne'] - s0['wolne'], przyw_oplog, przyw_dziennik, ok]


def zapisz(wynik, row):
    nowy = not os.path.exists(wynik)
    with open(wynik, 'a', newline='') as f:
        w = csv.writer(f)
        if nowy:
            w.writerow(NAGLOWEK)
        w.writerow(row)
    print(' | '.join(str(x) for x in row), flush=True)


def run(scenariusze=None, powtorzenia=3, sprawdz_logike=False, wynik='wyniki_mongodb.csv', bez_checkpoint=True):
    ids = bck.VALID
    if scenariusze:
        ids = [s.strip() for s in scenariusze.split(',')]
        brak = [s for s in ids if s not in bck.SCENARIOS]
        if brak:
            raise ValueError(f"Nieznane scenariusze: {brak}")

    client, db = bck.connect()
    try:
        suma0 = suma(db) if sprawdz_logike else None
        for sid in ids:
            for proba in range(1, powtorzenia + 1):
                ctx = bck.prepare_context(db, sid)
                if not bez_checkpoint:
                    client.admin.command('fsync')
                s0 = stan(client, db)
                t = time.perf_counter()
                bck.execute(db, client, sid, ctx)
                ms = (time.perf_counter() - t) * 1000
                s1 = stan(client, db)
                s2 = None
                if bck.SCENARIOS[sid][1] is not None:
                    bck.restore(db, client, sid, ctx)
                    s2 = stan(client, db)
                ok = ''
                if sprawdz_logike:
                    ok = suma(db) == suma0
                zapisz(wynik, wiersz(client, sid, proba, ms, s0, s1, s2, ok))
                if sprawdz_logike and not ok:
                    raise RuntimeError(f'Po cyklu {sid} zawartość logiczna różni się od wyjściowej')
    finally:
        client.close()


def run_call(scenariusz, params, wynik='wyniki_mongodb_python.csv', bez_checkpoint=True):
    if scenariusz not in FUNKCJE:
        raise ValueError(f"Nieznana funkcja: {scenariusz}")
    fn = getattr(bck, scenariusz)
    client, db = bck.connect()
    try:
        if not bez_checkpoint:
            client.admin.command('fsync')
        s0 = stan(client, db)
        t = time.perf_counter()
        wynik_funkcji = fn(**params)
        ms = (time.perf_counter() - t) * 1000
        s1 = stan(client, db)
        zapisz(wynik, wiersz(client, scenariusz, 1, ms, s0, s1, None, ''))
        return wynik_funkcji
    finally:
        client.close()
