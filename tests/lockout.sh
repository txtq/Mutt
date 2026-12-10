#!/bin/bash
# Wrong codes: someone guessing from one place locks only themselves out;
# many places together close the account to new browsers but not the owner's.
# Also: uploaded HTML and SVG come back as harmless text or sandboxed.
SP="$1"; B=localhost:${MUTT_TEST_PORT:-8099}
source "$(dirname "$0")/lib.sh"
J=(-H Content-Type:application/json -H X-Mutt:1); O=(-b "$SP/o.txt" -c "$SP/o.txt")
rm -f "$SP/o.txt"
from() { curl -s "${J[@]}" -H "X-Forwarded-For: $1" -X POST $B/api/auth/login -d "{\"username\":\"owner\",\"pin\":\"$2\"}"; }
code() { curl -s -o /dev/null -w '%{http_code}' "${J[@]}" -H "X-Forwarded-For: $1" "${@:3}" -X POST $B/api/auth/login -d "{\"username\":\"owner\",\"pin\":\"$2\"}"; }
echo "signup: $(curl -s -o /dev/null -w '%{http_code}' "${O[@]}" "${J[@]}" -X POST $B/api/auth/signup -d '{"username":"owner","pin":"123493"}')"
echo "device cookie: $(grep -c mutt_device "$SP/o.txt")"
for i in 1 2 3 4 5 6; do echo "1.1.1.1 miss $i: $(from 1.1.1.1 0000)"; done
echo "1.1.1.1 right code (expect 429): $(code 1.1.1.1 123493)"
echo "2.2.2.2 right code, new browser (expect 200): $(code 2.2.2.2 123493)"
echo "made-up address in front of a locked-out one (expect 429): $(code '8.8.8.8, 1.1.1.1' 123493)"
for i in 1 2 3 4 5 6; do from "2001:db8::$i" 000000 > /dev/null; done
echo "same IPv6 /64, 7th address (expect 429): $(from 2001:db8::7 000000)"
# A 4-digit guess can only open a 4-digit code, so those stop after 10 misses a day.
echo "after 10 misses, a 4-digit guess from a new place (expect 429): $(code 7.7.7.7 1234)  6-digit (expect 401): $(code 7.7.7.8 000001)"
for n in $(seq 10 17); do for i in 1 2 3 4 5; do from "9.9.9.$n" 000000 > /dev/null; done; done
# The day is counted from the first of those misses, so a busy machine loses a few seconds
# before this asks: the wait only has to be within a minute of 24 hours.
echo "after 40+ misses, new browser (expect 429): $(from 3.3.3.3 123456 | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['error'], 'retryAfter within a minute of 24 hours:', 86340 <= d.get('retryAfter', 0) <= 86400)")"
echo "after 40+ misses, owner's browser (expect 200): $(code 4.4.4.4 123493 -b "$SP/o.txt")"
echo "owner's browser, wrong code (expect 401): $(code 4.4.4.4 9999 -b "$SP/o.txt")"
printf '<script>alert(1)</script>' > "$SP/x.html"
printf '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>' > "$SP/x.svg"
for f in x.html x.svg; do
  ID=$(curl -s "${O[@]}" -H X-Mutt:1 -H 'Content-Type: text/html' --data-binary @"$SP/$f" "$B/api/upload?name=$f" | python3 -c "import json,sys; print(json.load(sys.stdin)['block']['id'])")
  echo "$f served as: $(curl -s -D - -o /dev/null "${O[@]}" "$B/f/$ID" | grep -i -E '^(content-type|content-security-policy):' | tr -d '\r' | tr '\n' ' ')"
done
# Planet codes: guessing one is limited the same way, but counted apart, so it
# never locks the owner out of signing in.
P=(-b "$SP/p.txt" -c "$SP/p.txt"); G=(-b "$SP/g.txt" -c "$SP/g.txt"); rm -f "$SP/p.txt" "$SP/g.txt"
curl -s -o /dev/null "${P[@]}" "${J[@]}" -X POST $B/api/auth/signup -d '{"username":"sharer","pin":"555593"}'
curl -s -o /dev/null "${G[@]}" "${J[@]}" -X POST $B/api/auth/signup -d '{"username":"guesser","pin":"666693"}'
PL=$(curl -s "${P[@]}" "${J[@]}" -X POST $B/api/drawers -d '{"title":"Shared","visibility":"pin"}' | python3 -c "import json,sys; print(json.load(sys.stdin)['drawer']['id'])")
curl -s -o /dev/null "${P[@]}" "${J[@]}" -X PUT $B/api/drawers/$PL/code -d '{"code":"7070"}'
guess() { curl -s "${G[@]}" "${J[@]}" -H "X-Forwarded-For: $1" -X POST $B/api/galaxy/sharer/unlock -d "{\"pin\":\"$2\",\"drawer\":\"$PL\"}" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('error') or d.get('opened'))"; }
for i in 1 2 3 4 5 6; do echo "planet code miss $i: $(guess 5.5.5.5 0000)"; done
echo "right planet code after misses (expect wait): $(guess 5.5.5.5 7070)"
echo "other place, right planet code: $(guess 6.6.6.6 7070)"
echo "sharer signs in from the guessing place (expect 200): $(curl -s -o /dev/null -w '%{http_code}' "${J[@]}" -H 'X-Forwarded-For: 5.5.5.5' -X POST $B/api/auth/login -d '{"username":"sharer","pin":"555593"}')"
# Getting back in without an identity: a recovery key from sign-up, a code
# set from a device that signed in before, and a reset asked of whoever runs
# Mutt (MUTT_ADMIN=boss, MUTT_ADMIN_KEY=test-admin-key in the test server).
R=(-b "$SP/r.txt" -c "$SP/r.txt"); rm -f "$SP/r.txt"
KEY=$(curl -s "${R[@]}" "${J[@]}" -X POST $B/api/auth/signup -d '{"username":"forgetful","pin":"482916"}' | python3 -c "import json,sys; print(json.load(sys.stdin).get('recoveryKey',''))")
echo "sign-up gives a recovery key: $(echo "$KEY" | grep -c -E '^[0-9A-Z]{4}(-[0-9A-Z]{4}){3}$')"
curl -s -o /dev/null "${R[@]}" "${J[@]}" -X PUT $B/api/me/name -d '{"name":"  Sam   from climbing "}'
echo "name, as others see it: $(curl -s "${O[@]}" $B/api/galaxy/forgetful | python3 -c "import json,sys; print(json.load(sys.stdin)['user']['name'])")"
echo "name, in the people search finds: $(curl -s "${O[@]}" $B/api/users | python3 -c "import json,sys; print(json.load(sys.stdin)['names'].get('forgetful'))")"
echo "forgot code on a browser that signed in before: $(status "${R[@]}" "${J[@]}" -X POST $B/api/me/pin -d '{"forgot":true,"next":"583920"}')"
rule "a session without that browser's device cookie set a code without the old one" "$(status -b "mutt_session=$(grep mutt_session "$SP/r.txt" | awk '{print $7}')" "${J[@]}" -X POST $B/api/me/pin -d '{"forgot":true,"next":"583921"}')" 403
echo "wrong key: $(curl -s "${J[@]}" -H 'X-Forwarded-For: 7.7.7.1' -X POST $B/api/auth/recover -d '{"username":"forgetful","key":"AAAA-AAAA-AAAA-AAAA","pin":"719305"}')"
NEWKEY=$(curl -s "${J[@]}" -H 'X-Forwarded-For: 7.7.7.2' -X POST $B/api/auth/recover -d "{\"username\":\"forgetful\",\"key\":\"$(echo "$KEY" | tr 'A-Z' 'a-z' | tr -d '-')\",\"pin\":\"719305\"}" | python3 -c "import json,sys; print(json.load(sys.stdin).get('recoveryKey',''))")
echo "key typed loosely sets a new code and gives a new key: $(test -n "$NEWKEY" && test "$NEWKEY" != "$KEY" && echo yes)"
rule "a recovery key worked twice" "$(status "${J[@]}" -H 'X-Forwarded-For: 7.7.7.3' -X POST $B/api/auth/recover -d "{\"username\":\"forgetful\",\"key\":\"$KEY\",\"pin\":\"719306\"}")" 401
echo "signs in with the new code: $(status "${J[@]}" -H 'X-Forwarded-For: 7.7.7.4' -X POST $B/api/auth/login -d '{"username":"forgetful","pin":"719305"}')"
echo "reset request (known / unknown name): $(curl -s "${J[@]}" -H 'X-Forwarded-For: 7.7.7.5' -X POST $B/api/auth/reset-request -d '{"username":"forgetful","note":"it is Sam, text me"}') $(curl -s "${J[@]}" -H 'X-Forwarded-For: 7.7.7.5' -X POST $B/api/auth/reset-request -d '{"username":"nobody-here","note":"x"}')"
rule "someone who doesn't run Mutt could read reset requests" "$(status "${O[@]}" $B/api/admin/resets) $(status -H 'X-Mutt-Admin: wrong' $B/api/admin/resets)" "404 404"
ASK=$(curl -s -H 'X-Mutt-Admin: test-admin-key' $B/api/admin/resets)
echo "requests, as the admin key sees them: $(echo "$ASK" | python3 -c "import json,sys; print([(r['username'], r['name'], r['note'], r['hasKey']) for r in json.load(sys.stdin)['requests']])")"
LINK=$(curl -s -H 'X-Mutt-Admin: test-admin-key' -H X-Mutt:1 -X POST "$B/api/admin/resets/$(echo "$ASK" | python3 -c "import json,sys; print(json.load(sys.stdin)['requests'][0]['id'])")/link" | python3 -c "import json,sys; print(json.load(sys.stdin)['link'])")
TOKEN=${LINK##*=}
echo "link opens for: $(curl -s $B/api/auth/reset/$TOKEN)"
echo "link sets a new code: $(status "${J[@]}" -X POST $B/api/auth/reset/$TOKEN -d '{"pin":"640271"}')"
rule "a reset link worked twice" "$(status "${J[@]}" -X POST $B/api/auth/reset/$TOKEN -d '{"pin":"640272"}')" 404
echo "requests left: $(curl -s -H 'X-Mutt-Admin: test-admin-key' $B/api/admin/resets)"
# The Share menu key ("Send to Mutt"): it adds files as if dropped in the void, and does nothing else.
SK=$(curl -s "${O[@]}" "${J[@]}" -X POST $B/api/me/send-key | python3 -c "import json,sys; print(json.load(sys.stdin)['sendKey'])")
echo "send key made, how many the account has: $(curl -s "${O[@]}" $B/api/me | python3 -c "import json,sys; print(json.load(sys.stdin)['user']['sendKeys'])")"
send() { curl -s -w ' %{http_code}' -H X-Mutt:1 "$@" $B/api/send | python3 -c "import json,sys; t=sys.stdin.read(); b,c=t.rsplit(' ',1); print(c, json.loads(b)['said'])"; }
printf 'Ideas for the garden shed\n\nPaint it green, new hinges on the door.\n' > "$SP/shed"
echo "a note sent with the key: $(send -H "Authorization: Bearer $SK" -H 'X-Mutt-Name: Shed – café' -H 'X-Mutt-Ext: txt' --data-binary @"$SP/shed")"
python3 -c "import base64,sys; sys.stdout.buffer.write(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='))" > "$SP/dot.png"
echo "a note sent in chunks (no length first, as Shortcuts may): $(send -H "Authorization: Bearer $SK" -H 'Transfer-Encoding: chunked' -H 'X-Mutt-Name: chunked.txt' --data-binary @"$SP/shed")"
echo "a picture sent with the key: $(send -H "Authorization: Bearer $SK" -H 'X-Mutt-Name: IMG_0042' -H 'X-Mutt-Ext: PNG' --data-binary @"$SP/dot.png")"
echo "the picture waits as a star: $(curl -s "${O[@]}" $B/api/galaxy | python3 -c "import json,sys; s=[b for b in json.load(sys.stdin)['stars'] if b['fileName']=='IMG_0042.png']; print(len(s), s[0]['meta'].get('sortWhenSeen'))")"
rule "the send route took a file with a cookie and no key" "$(send "${O[@]}" --data-binary @"$SP/shed")" "401 Mutt didn’t know that key. Make a new one in Mutt: your account, Share menu."
rule "the Share menu key opened something other than sending" "$(status -H "Authorization: Bearer $SK" $B/api/galaxy) $(status -H "Authorization: Bearer $SK" $B/api/me)" "401 401"
SK2=$(curl -s "${O[@]}" "${J[@]}" -X POST $B/api/me/send-key | python3 -c "import json,sys; print(json.load(sys.stdin)['sendKey'])")
echo "a second device's key, the first still works: $(send -H "Authorization: Bearer $SK2" -H 'X-Mutt-Name: two.txt' --data-binary @"$SP/shed" | cut -d' ' -f1) $(send -H "Authorization: Bearer $SK" -H 'X-Mutt-Name: one.txt' --data-binary @"$SP/shed" | cut -d' ' -f1)"
curl -s -o /dev/null "${O[@]}" "${J[@]}" -X DELETE $B/api/me/send-key
rule "a Share menu key worked after it was turned off" "$(send -H "Authorization: Bearer $SK" -H 'X-Mutt-Name: late.txt' --data-binary @"$SP/shed" | cut -d' ' -f1)" 401

# ---- getting back in (11b), inside the app only: named people vouch, the way opens after one day,
# every device can cancel; a device that signed in with the code lets a new one in; no yes is blind.
L=(-b "$SP/l.txt" -c "$SP/l.txt"); F=(-b "$SP/f.txt" -c "$SP/f.txt"); X=(-b "$SP/x.txt" -c "$SP/x.txt"); N=(-b "$SP/n.txt" -c "$SP/n.txt")
rm -f "$SP/l.txt" "$SP/f.txt" "$SP/x.txt" "$SP/n.txt"
JA=("${J[@]}" -H X-Mutt-App:0.1)
pick() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }
LKEY=$(curl -s "${L[@]}" "${J[@]}" -X POST $B/api/auth/signup -d '{"username":"lost","pin":"581736"}' | pick "d.get('recoveryKey','')")
curl -s -o /dev/null "${F[@]}" "${J[@]}" -X POST $B/api/auth/signup -d '{"username":"friend","pin":"581737"}'
curl -s -o /dev/null "${X[@]}" "${J[@]}" -X POST $B/api/auth/signup -d '{"username":"stranger","pin":"581738"}'
curl -s -o /dev/null "${J[@]}" -X POST $B/api/auth/signup -d '{"username":"nobodyset","pin":"581739"}'
ask() { curl -s "${JA[@]}" -H "X-Forwarded-For: $1" -X POST $B/api/auth/ask -d "{\"username\":\"$2\",\"kind\":\"$3\"}"; }
enter() { status "${JA[@]}" "${@:5}" -H "X-Forwarded-For: $1" -X POST $B/api/auth/ask/enter -d "{\"username\":\"$2\",\"ask\":\"$3\",\"pin\":\"$4\"}"; }
asks() { curl -s "$@" "${JA[@]}" $B/api/me/asks; }
theirs() { asks "$@" | pick "' '.join(a['id'] + ':' + a['digits'] for a in d['theirs'])"; }
mine() { local k=$1; shift; asks "${L[@]}" | pick "' '.join(a['id'] + ':' + a['digits'] for a in d['mine'] if a['kind'] == '$k' and not a['by'])"; }
yes() { local id=${1%%:*} dg=${1##*:}; shift; status "$@" "${JA[@]}" -X POST $B/api/me/asks/$id/yes -d "{\"digits\":\"$dg\"}"; }
name() { status "${L[@]}" "${JA[@]}" -X POST $B/api/me/trusted -d "{\"username\":\"$1\",\"pin\":\"$2\"${3:+,\"remove\":true}}"; }
opennow() { MUTT_DATA_DIR="$SP/data" python3 -c "
from mutt import db; c = db.connect(); c.execute('UPDATE vouches SET opens_at = opens_at - 86401 WHERE opens_at IS NOT NULL'); c.commit()"; }
rule "the website could reach the app's vouches" "$(status "${J[@]}" -X POST $B/api/auth/ask -d '{"username":"lost","kind":"vouch"}') $(status "${L[@]}" "${J[@]}" $B/api/me/asks) $(status "${L[@]}" "${J[@]}" -X POST $B/api/me/trusted -d '{"username":"friend","pin":"581736"}')" "404 404 404"
echo "naming a trusted person: $(name friend 581736)"
rule "a trusted person was named or unnamed without the code" "$(name stranger 000000) $(name friend 000000 rm)" "403 403"
rule "the wait for a vouch is not one day" "$(asks "${L[@]}" | pick "d['wait']")" 86400
shape() { ask "$1" "$2" vouch | pick "sorted(d) == ['ask','digits'] and len(d['ask']) > 30"; }
rule "asking told whether a name exists or has a trusted person" "$(shape 8.8.0.1 lost) $(shape 8.8.0.2 nobodyset) $(shape 8.8.0.3 no-such-person)" "True True True"
took() { curl -s -o /dev/null -w '%{time_total}' "${JA[@]}" -H "X-Forwarded-For: $1" -X POST $B/api/auth/ask -d "{\"username\":\"$2\",\"kind\":\"vouch\"}"; }
rule "asking took less time for a missing name" "$(python3 -c "import sys; print(all(float(t) >= 0.25 for t in sys.argv[1:]))" $(took 8.8.0.4 nobodyset) $(took 8.8.0.5 no-such-person) $(took 8.8.0.6 nobodyset))" True
# the database busy (another write holds it for 2 s): a real name still answers as soon as a missing one
lostasks() { MUTT_DATA_DIR="$SP/data" python3 -c "
from mutt import db; c = db.connect(); print(c.execute('SELECT COUNT(*) FROM vouches v JOIN users u ON u.id = v.user_id WHERE u.username = ?', ('lost',)).fetchone()[0])"; }
BEFORE=$(lostasks); rm -f "$SP/held"
MUTT_DATA_DIR="$SP/data" python3 -c "
from mutt import db; import time; c = db.connect(); c.execute('BEGIN IMMEDIATE'); open('$SP/held', 'w').write('held'); time.sleep(2); c.execute('ROLLBACK')" & HOLD=$!
sleep 0.3
rule "a real name answered slower while the database was busy" "$(cat "$SP/held" 2>/dev/null) $(python3 -c "import sys; print(all(0.25 <= float(t) < 0.6 for t in sys.argv[1:]))" $(took 8.8.0.7 lost) $(took 8.8.0.8 no-such-person))" "held True"
wait $HOLD; sleep 0.5   # (its ask is written once the database is free: before the cancel below)
rule "a real name's ask asked while the database was busy was lost" "$(( $(lostasks) - BEFORE ))" 1
curl -s -o /dev/null "${L[@]}" "${JA[@]}" -X POST $B/api/me/asks/cancel
# a cancelled vouch lets nobody in; a yes is never blind
T=$(ask 8.8.1.1 lost vouch | pick "d['ask']"); ID=$(theirs "${F[@]}")
rule "a person not named could answer an ask" "$(theirs "${X[@]}") $(yes "$ID" "${X[@]}")" " 404"
rule "a yes was given blind" "$(yes "${ID%%:*}:000" "${F[@]}")" 400
echo "the trusted person says yes: $(yes "$ID" "${F[@]}")"
echo "the account's devices see it: $(asks "${L[@]}" | pick "[a['by'] for a in d['mine']]")"
rule "someone got in by a vouch before the wait" "$(enter 8.8.1.2 lost "$T" 735294)" 401
echo "a device cancels: $(curl -s "${L[@]}" "${JA[@]}" -X POST $B/api/me/asks/cancel | pick "d['cancelled']")"
opennow
rule "a cancelled vouch let someone in" "$(enter 8.8.1.3 lost "$T" 735294)" 401
# a vouch from someone no longer named does nothing
T=$(ask 8.8.2.1 lost vouch | pick "d['ask']"); yes "$(theirs "${F[@]}")" "${F[@]}" >/dev/null
name friend 581736 rm >/dev/null; opennow
rule "a vouch from someone no longer named let someone in" "$(enter 8.8.2.2 lost "$T" 735294)" 401
name friend 581736 >/dev/null
# a device: an ask never ends another's; only a device that signed in with the code says yes
D1=$(ask 8.8.4.1 lost device | pick "d['ask']"); D2=$(ask 8.8.4.2 lost device | pick "d['ask']")
rule "an ask ended another's" "$(mine device | wc -w | tr -d ' ')" 2
DID=$(mine device | cut -d' ' -f1)
rule "another account let a device in" "$(yes "$DID" "${X[@]}")" 404
rule "a device got in before anyone said yes" "$(enter 8.8.4.3 lost "$D1" "") $(enter 8.8.4.3 lost "$D2" "")" "401 401"
echo "the account's device says yes: $(yes "$DID" "${L[@]}")"
echo "the new device is in: $(enter 8.8.4.4 lost "$D1" "" -c "$SP/n.txt") $(status "${N[@]}" "${J[@]}" $B/api/me)"
rule "a device's ask let in twice" "$(enter 8.8.4.5 lost "$D1" "")" 401
rule "a device let in by an ask let another in" "$(yes "$(mine device)" "${N[@]}")" 403
rule "a device let in by an ask set a code without the old" "$(status "${N[@]}" "${JA[@]}" -X POST $B/api/me/pin -d '{"forgot":true,"next":"735111"}')" 403
# wrong tries at a way in are locked out, apart from signing in, and every failure looks the same
D3=$(ask 8.8.6.1 lost device | pick "d['ask']"); yes "$(mine device)" "${L[@]}" >/dev/null
for i in 1 2 3 4 5 6; do enter 8.8.6.2 lost "wrong-$i-aaaaaaaaaaaaaaaaaaaaaaaaaaa" "" >/dev/null; done
rule "guessing an ask's way in was not locked out" "$(enter 8.8.6.2 lost "$D3" "")" 401
rule "wrong asks locked the owner's sign-in" "$(status "${J[@]}" -H 'X-Forwarded-For: 8.8.6.2' -X POST $B/api/auth/login -d '{"username":"lost","pin":"581736"}')" 200
same() { curl -s "${JA[@]}" -H "X-Forwarded-For: $1" -X POST $B/api/auth/ask/enter -d "{\"username\":\"$2\",\"ask\":\"wrong-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"}"; }
rule "a way in told whether a name exists" "$([ "$(same 8.8.6.3 lost)" = "$(same 8.8.6.4 no-such-person)" ] && echo same)" same
# a new code (from the app) ends open asks and the trusted people
ask 8.8.7.1 lost vouch >/dev/null; ask 8.8.7.1 lost device >/dev/null
curl -s -o /dev/null "${L[@]}" "${JA[@]}" -X POST $B/api/me/pin -d '{"current":"581736","next":"581740"}'
rule "a new code left open asks or trusted people" "$(asks "${L[@]}" | pick "len(d['mine']) + len(d['trusted'])")" 0
name friend 581740 >/dev/null
# a vouch after the wait sets a new code, once; the other devices end; a key already made still works
T=$(ask 8.8.5.1 lost vouch | pick "d['ask']"); yes "$(theirs "${F[@]}")" "${F[@]}" >/dev/null
opennow
echo "after the wait, in with a new code: $(enter 8.8.5.2 lost "$T" 735294) $(status "${J[@]}" -X POST $B/api/auth/login -d '{"username":"lost","pin":"735294"}')"
rule "a vouch let in twice" "$(enter 8.8.5.3 lost "$T" 735295)" 401
rule "the other devices stayed signed in after a vouch" "$(status "${L[@]}" "${J[@]}" $B/api/me)" 401
RB=$(printf '{"username":"lost","key":"%s","pin":"735299"}' "$LKEY")
rule "a key already made stopped working after a vouch" "$(status "${J[@]}" -H 'X-Forwarded-For: 8.8.5.4' -X POST $B/api/auth/recover -d "$RB")" 200
# a reset by the recovery key (or a reset link) ends a vouch said yes to and the trusted people, as a new code does
echo "signed in again, friend named again: $(status "${L[@]}" "${JA[@]}" -H 'X-Forwarded-For: 8.8.9.0' -X POST $B/api/auth/login -d '{"username":"lost","pin":"735299"}') $(name friend 735299)"
LKEY=$(curl -s "${L[@]}" "${JA[@]}" -X POST $B/api/me/recovery-key | pick "d['recoveryKey']")
T=$(ask 8.8.9.1 lost vouch | pick "d['ask']"); yes "$(theirs "${F[@]}")" "${F[@]}" >/dev/null
RB=$(printf '{"username":"lost","key":"%s","pin":"735318"}' "$LKEY")
echo "the owner resets by the recovery key on the website: $(status "${J[@]}" -c "$SP/l.txt" -H 'X-Forwarded-For: 8.8.9.2' -X POST $B/api/auth/recover -d "$RB")"
rule "a reset left the trusted people" "$(asks "${L[@]}" | pick "len(d['trusted'])")" 0
opennow
rule "a reset by the recovery key left a vouch open" "$(enter 8.8.9.3 lost "$T" 735327)" 401
