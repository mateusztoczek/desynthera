from pathlib import Path


def run(target:str, command: str, **params):
    if command in ("measure","measure_call"):
        match target:
            case "postgres" | "postgress":
                from benchmark import measure_postgres as measure
            case "mongodb":
                from benchmark import measure_mongodb as measure
            case _:
                raise ValueError(f"Measurement not supported for: {target}")
        if command=="measure": return measure.run(**params)
        return measure.run_call(**params)

    match target:
        case "sqlserver":
            from benchmark.database import sqlserver

            if command=="scenario":
                return sqlserver.run_scenario(**params)
            if command=="prepare_samples":
                return sqlserver.prepare_samples()
            if command=="idx_on":
                return sqlserver.idx_on()
            if command=="idx_off":
                return sqlserver.idx_off()
            bck=sqlserver
        case "postgres" | "postgress":
            from benchmark.database import postgres

            if command=="scenario":
                return postgres.run_scenario(**params)
            if command=="prepare_samples":
                return postgres.prepare_samples()
            if command=="idx_on":
                return postgres.idx_on()
            if command=="idx_off":
                return postgres.idx_off()
            bck=postgres
        case "mongodb":
            from benchmark.database import mongodb

            if command=="scenario":
                return mongodb.run_scenario(**params)
            if command=="prepare_samples":
                return mongodb.prepare_samples()
            if command=="idx_on":
                return mongodb.idx_on()
            if command=="idx_off":
                return mongodb.idx_off()
            bck=mongodb
        case _:
            raise ValueError(f"Not supported: {target}")

    match command:
        case "fix_observation":
            return bck.fix_observation(**params)
        case "remove_medication":
            return bck.remove_medication(**params)
        case "register_patient_death":
            return bck.register_patient_death(**params)
        case "register_new_allergy":
            return bck.register_new_allergy(**params)
        case _:
            raise ValueError(f"Not supported: {command}")
