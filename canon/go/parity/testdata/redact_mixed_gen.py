"""REVIEW-1770b's differential fuzz: lines that hold several secrets each, with what Python's frostline_report.scrub_bytes makes of
them. parity/redact_floor_test.go runs it: python3 -B -I redact_mixed_gen.py TOOLS OUT SEED N."""
import base64, json, random, sys
sys.path.insert(0, sys.argv[1])
import frostline_report as FR
random.seed(int(sys.argv[3]))
names = ['token','Token','TOKEN','password','passwd','pwd','secret','api_key','apiKey','api-key','apikey','client_secret','secret_key',
 'access_key','access_token','refresh_token','auth_token','AWS_SECRET_ACCESS_KEY','x-token','mytoken','userPassword','pass','pin',
 'cookie','Cookie','Set-Cookie','authorization','Authorization','bearer','Bearer','\u212aey','to\u212aen','pa\u017f\u017fword','tokens','secrets']
seps = ['=',':',': ',' = ','":"','": "',"':'",'\\":\\"','%3D','\\u003d','= "',":'",'=\'','\t=\t','\v:\v','"=', ' :', ':\n', '=\r']
vals = ['Zq9SECRETx7Kp2Lm4Nw','"Zq9SECRETx7Kp2Lm4Nw"',"'Zq9SECRETx7Kp2Lm4Nw'",'Zq9SECRET x7Kp','<redacted>','null','abc','Zq9SECRETx7Kp2Lm4Nw&x=1',
 'Zq9SECRETx7Kp2Lm4Nw;','Zq9SECRETx7Kp2Lm4Nw}','Zq9SECRETx7Kp2Lm4Nw]','{"a":1}','[1,2]','-----BEGIN RSA PRIVATE KEY-----',
 'Bearer Zq9SECRETx7Kp2Lm4Nw','Basic Zq9SECRETx7Kp2Lm4Nw','"'+'A'*130+'Zq9SECRETx7Kp2Lm4Nw"','A'*130+'Zq9SECRETx7Kp2Lm4Nw','/Zq9SECRETx7Kp2Lm4Nw',
 '\\"Zq9SECRETx7Kp2Lm4Nw\\"','%22Zq9SECRETx7Kp2Lm4Nw%22','Zq9SECRETx7Kp2Lm4Nw\\']
pre = ['','x','_','-','"',"'",'{','?','&',' ','a.','{"','\\','/', 'https://u:p@h/?', 'frostline-text-cmd after=', 'ghp_','AKIA','eyJ']
other = ['ghp_'+'a1B2'*6,'AKIAIOSFODNN7EXAMPLE','eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl','sk-'+'a'*24,'xoxb-1234567890-abc',
 'https://user:Zq9SECRETx7Kp2Lm4Nw@host/x','Cookie: sid=Zq9SECRETx7Kp2Lm4Nw','frostline-text-cmd after=Zq9SECRETx7Kp2Lm4Nw queued_ms=3',
 '-----BEGIN PRIVATE KEY-----\nMIIBZq9SECRETx7Kp2Lm4Nw\n-----END PRIVATE KEY-----','Fl-Zq9SECRETx7Kp2Lm4Nw','frosty0a1b2c','a@b.io','8.8.8.8',
 # longer than Python's cookie shape reads, and key lines that do not pair
 'Cookie: '+'a'*4100,'-----BEGIN PRIVATE KEY-----','-----END PRIVATE KEY-----','-----BEGIN PGP PRIVATE KEY BLOCK-----',
 '-----END PGP PRIVATE KEY BLOCK-----','Zq9SECRETx7Kp2Lm4Nw']
cases=[]
for n in range(int(sys.argv[4])):
    parts=[]
    for _ in range(random.randint(1,4)):
        r=random.random()
        if r<0.7: parts.append(random.choice(pre)+random.choice(names)+random.choice(seps)+random.choice(vals))
        else: parts.append(random.choice(other))
        parts.append(random.choice([' ','',',','&',';','\n',' | ','\t']))
    t=''.join(parts).encode('utf-8','surrogatepass')
    ipe=random.random()<0.5
    out=FR.scrub_bytes(t, (), ipe)
    cases.append(dict(in_b64=base64.b64encode(t).decode(), py_b64=base64.b64encode(out).decode(), ip_email=ipe))
json.dump(cases, open(sys.argv[2],'w'))
