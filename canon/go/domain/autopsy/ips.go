package autopsy

import (
	"errors"
	"fmt"
	"math/big"
	"strings"
)

var errIPS = errors.New("invalid IPS JSON")

// parseIPS is _parse_ips_crash: Apple's .ips crash report, as one JSON object or two (a header and the body).
func parseIPS(text, rel string, syms *symbolTable, s scrubber, b *Budget) (*Obj, error) {
	text = pyStrip(text)
	if reason := checkJSONDepth(text, b); reason != "" {
		return nil, errors.New(reason) //nolint:err113 // the reason is the note of the artifact
	}
	if text == "" {
		return nil, nil //nolint:nilnil // an empty report is not an error and has no crash
	}
	var objs []*Obj
	idx := 0
	for idx < len(text) && b.TimeLeft() {
		for idx < len(text) {
			r, size := decodeRune(text[idx:])
			if !pySpace(r) {
				break
			}
			idx += size
		}
		if idx >= len(text) {
			break
		}
		v, end, err := rawDecode(text, idx)
		if err != nil {
			return nil, errIPS
		}
		if o, ok := v.(*Obj); ok {
			objs = append(objs, o)
		}
		idx = end
	}
	if len(objs) == 0 {
		return nil, nil //nolint:nilnil // a report with no object has no crash
	}
	body := objs[len(objs)-1]
	hdr := NewObj()
	if len(objs) > 1 {
		hdr = objs[0]
	}
	exc := asObj(body.Get("exception"))
	sigName := firstTruthy(exc.Get("signal"), hdr.Get("signal"))
	excType := firstTruthy(exc.Get("type"), hdr.Get("exception_type"))
	sigNum, hasSig := signalNumbers[strings.ToUpper(pyStr(firstTruthy(sigName, "")))]
	faultIdx := body.Get("faultingThread")
	threads, _ := body.Get("threads").([]value)
	used, _ := body.Get("usedImages").([]value)
	frames := []value{}
	var threadInfo value
	if i, ok := intIn(faultIdx, len(threads)); ok {
		th := asObj(threads[i])
		threadInfo = NewObj("tid", th.Get("id"), "name", s.str(firstTruthy(th.Get("name"), th.Get("queue")), 80), "index", faultIdx)
		list, _ := th.Get("frames").([]value)
		for i, f := range first(list, stackCap) {
			fr, ok := f.(*Obj)
			if !ok {
				continue
			}
			var img *Obj
			if k, ok := intIn(fr.Get("imageIndex"), len(used)); ok {
				img = asObj(used[k])
			} else {
				img = NewObj()
			}
			imgName, hasName := basenameValue(firstTruthy(img.Get("name"), img.Get("path")))
			off := fr.Get("imageOffset")
			base := img.Get("base")
			var addr value
			if isInt(base) && isInt(off) {
				addr = new(big.Int).Add(bigOf(base), bigOf(off))
			}
			sym := fr.Get("symbol")
			how := "maps"
			if truthy(sym) {
				how = "ips"
			}
			if !truthy(sym) && hasName && imgName != "" && isInt(off) {
				if offN := bigOf(off); offN.IsInt64() {
					if found, h2, ok := syms.lookup(imgName, true, offN.Int64()); ok {
						sym, how = found, h2
					}
				}
			}
			var addrS, imgV, offS, symV value
			if addr != nil {
				addrS = hex0x(bigOf(addr))
			}
			if hasName {
				imgV = imgName
			}
			if isInt(off) {
				offS = hex0x(bigOf(off))
			}
			if truthy(sym) {
				symV = s.str(sym, 180)
			}
			frames = append(frames, NewObj("index", int64(i), "address", addrS, "image", imgV, "offset", offS, "symbol", symV,
				"symbolized_by", how, "source", fmt.Sprintf("%s:1", rel)))
		}
	}
	procName := s.str(firstTruthy(body.Get("procName"), hdr.Get("app_name"), hdr.Get("procName")), 80)
	kind := "crash"
	if hasSig && sigNum == 6 {
		kind = "abort"
	}
	var signal value
	if truthy(sigName) || hasSig {
		var number, name value
		if hasSig {
			number = sigNum
		}
		name = sigName
		if !truthy(sigName) {
			name = nil
			if hasSig && sigNum != 0 {
				name = signalNames[sigNum]
			}
		}
		signal = NewObj("number", number, "name", name, "code", exc.Get("codes"))
	}
	procStr := "app"
	if truthy(procName) {
		procStr = pyStr(procName)
	}
	role := "app"
	if name, ok := procName.(string); ok && daemonProcs[name] {
		role = "daemon"
	}
	excerpt := s.text(fmt.Sprintf("%s %s in %s", pyStr(firstTruthy(excType, "IPS")), pyStr(firstTruthy(sigName, "")), procStr), excerptMax)
	return NewObj(
		"kind", kind,
		"signal", signal,
		"fault_address", s.str(firstTruthy(exc.Get("fault_address"), exc.Get("address")), 40),
		"abort_reason", s.str(firstTruthy(asObj(body.Get("termination")).Get("indicator"), excType), 200),
		"process", NewObj("name", procStr, "pid", firstTruthy(body.Get("pid"), hdr.Get("pid")), "role", role),
		"thread", threadInfo,
		"frames", frames,
		"file", rel,
		"line", int64(1),
		"excerpt", excerpt,
	), nil
}

func asObj(v value) *Obj {
	if o, ok := v.(*Obj); ok {
		return o
	}
	return NewObj()
}

// hex0x is f"0x{n:x}".
func hex0x(n *big.Int) string {
	if n.Sign() < 0 {
		return "-0x" + new(big.Int).Neg(n).Text(16)
	}
	return "0x" + n.Text(16)
}

// basenameValue is _basename_image of a JSON value (str() of it).
func basenameValue(v value) (string, bool) {
	if !truthy(v) {
		return "", false
	}
	return basenameImage(pyStr(v))
}
