"""Read-only search-index audit; --apply adds only missing current FTS rows."""
import argparse, json, sqlite3, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))


def audit(connection):
    connection.row_factory=sqlite3.Row
    indexed=[row['source_id'] for row in connection.execute('SELECT source_id FROM source_fts')]
    known=set(indexed)
    row=connection.execute("SELECT value FROM settings WHERE key='document_observation_supersessions'").fetchone()
    superseded=json.loads(row['value']) if row else {}
    sources=[dict(row) for row in connection.execute('SELECT s.id,s.text,s.method,f.project_id,f.active,f.name FROM sources s JOIN files f ON f.id=s.file_id')]
    missing=[row for row in sources if row['id'] not in known]
    repairable=[row for row in missing if row['active'] and row['text'].strip() and row['id'] not in superseded]
    return {'sources':len(sources),'indexed_rows':len(indexed),'duplicates':len(indexed)-len(known),
            'orphaned_ids':sorted(known-{row['id'] for row in sources}),
            'missing':[{**row,'superseded':row['id'] in superseded} for row in missing],
            'repairable':repairable}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    target=args.database.resolve()
    connection=sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)
    try:before=audit(connection)
    finally:connection.close()
    args.report.parent.mkdir(parents=True,exist_ok=True)
    # Save the exact planned additions before taking a short write transaction.
    args.report.write_text(json.dumps({'database':str(target),'before':before,'applied':False},ensure_ascii=False,indent=2),encoding='utf-8')
    inserted=[]
    if args.apply:
        from app.parsers import tokens
        planned={row['id']:tokens(row['text']) for row in before['repairable']}
        with sqlite3.connect(target,timeout=20) as connection:
            connection.execute('BEGIN IMMEDIATE')
            current=audit(connection)
            for row in current['repairable']:
                expected=next((old for old in before['repairable'] if old['id']==row['id']),None)
                if not expected or row['text']!=expected['text']:continue
                connection.execute('INSERT INTO source_fts(source_id,tokens) VALUES(?,?)',(row['id'],planned[row['id']]))
                inserted.append(row['id'])
        connection=sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)
        try:after=audit(connection)
        finally:connection.close()
        args.report.write_text(json.dumps({'database':str(target),'before':before,'after':after,'applied':True,'inserted_ids':inserted},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'report':str(args.report.resolve()),'missing':len(before['missing']),'repairable':len(before['repairable']),'inserted':len(inserted)},ensure_ascii=False))


if __name__=='__main__':main()
