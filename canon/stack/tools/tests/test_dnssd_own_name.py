"""A device's DNS-SD daemon knows the addresses of the machine's own name, and tells them to the programs on the device alone.

A service that a program registers is at that name. The daemon advertises no address of the machine (patch 0001), so a program that
found the service, its own or a neighbour's, had no address to connect to: NWConnection stayed in "preparing" for ever.

The upstream source is not in this tree, so the test compiles the functions that patch 0009 adds around a small stand-in for the
core. mdns_free is a macro that clears what it is given, as upstream's: freeing a record by its own field writes into freed memory.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PATCHES = Path(__file__).resolve().parents[4] / "runtime/arm-dnssd/patches"
PATCH = PATCHES / "0009-answer-the-machines-own-name-on-the-device.patch"
NO_SIX = (
    PATCHES / "0010-say-at-once-that-the-machines-own-name-has-no-IPv6-address.patch"
)

CORE_C = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define mDNSlocal static
#define mDNSNULL 0
#define mdns_calloc calloc
#define mdns_free(obj) do { free((void *)(obj)); (obj) = NULL; } while (0)
enum { kDNSType_A = 1, kDNSRecordTypeKnownUnique = 0x20, AuthRecordAny = 0, AuthRecordLocalOnly = 2 };
enum { mStatus_NoError = 0, mStatus_MemFree = -65792, mDNSAddrType_IPv4 = 4, mDNSAddrType_IPv6 = 6 };
typedef int mStatus;
typedef const void *mDNSInterfaceID;
#define mDNSInterface_LocalOnly ((mDNSInterfaceID)-2)
typedef struct { uint8_t b[4]; } mDNSv4Addr;
typedef struct { char c[256]; } domainname;
typedef struct NetworkInterfaceInfo { struct NetworkInterfaceInfo *next; mDNSInterfaceID InterfaceID; struct { int type; struct { mDNSv4Addr v4; } ip; } ip; } NetworkInterfaceInfo;
typedef struct AuthRecord AuthRecord;
typedef struct { NetworkInterfaceInfo *HostInterfaces; domainname MulticastHostname; AuthRecord *kept[16]; int count; } mDNS;
typedef void Callback(mDNS *, AuthRecord *, mStatus);
typedef struct { struct { mDNSv4Addr ipv4; } u; } RData;
struct AuthRecord { struct { RData *rdata; mDNSInterfaceID where; int type, kind; } resrec; RData data; domainname namestorage; int how; uintptr_t RRSet; void *RecordContext; Callback *RecordCallback; };
static void AssignDomainName(domainname *to, const domainname *from) { *to = *from; }
static void mDNS_SetupResourceRecord(AuthRecord *r, RData *d, mDNSInterfaceID where, int type, int ttl, int kind, int how, Callback *call, void *context)
{
    memset(r, 0, sizeof *r); r->resrec.rdata = &r->data; r->resrec.where = where; r->resrec.type = type; r->resrec.kind = kind;
    r->how = how; r->RecordCallback = call; r->RecordContext = context;
}
static mStatus mDNS_Register(mDNS *m, AuthRecord *r) { m->kept[m->count++] = r; return mStatus_NoError; }
static void mDNS_Deregister(mDNS *m, AuthRecord *r) { for (int k = 0; k < 16; k++) if (m->kept[k] == r) { m->kept[k] = 0; m->count--; } r->RecordCallback(m, r, mStatus_MemFree); }
@FUNCTIONS@
int main(void)
{
    NetworkInterfaceInfo six = {0, "eth0", {mDNSAddrType_IPv6}}, other = {&six, "docker0", {mDNSAddrType_IPv4, {{{198, 51, 100, 1}}}}}, eth = {&other, "eth0", {mDNSAddrType_IPv4, {{{192, 0, 2, 5}}}}};
    mDNS m = {&eth, {"box.local."}};
    for (int turn = 0; turn < 2; turn++) {
        SetupOwnAddresses(&m);
        for (int k = 0; k < m.count; k++) {
            AuthRecord *r = m.kept[k]; uint8_t *b = r->data.u.ipv4.b;
            if (r->how != AuthRecordLocalOnly || r->resrec.type != kDNSType_A || r->RRSet != m.kept[0]->RRSet || !r->RRSet) puts("WRONG");
            printf("%s %s %d.%d.%d.%d\n", r->namestorage.c, r->resrec.where == mDNSInterface_LocalOnly ? "any" : (const char *)r->resrec.where, b[0], b[1], b[2], b[3]);
        }
        ClearOwnAddresses(&m);
        printf("left %d\n", m.count);
    }
    return 0;
}
"""

ASK_C = r"""
#include <stdio.h>
#include <string.h>
enum { kDNSType_A = 1, kDNSType_AAAA = 28, QC_suppressed };
typedef struct { const char *MulticastHostname; } mDNS;
typedef struct { int qtype, InterfaceID; const char *qname; } DNSQuestion;
#define SameDomainName(a, b) (!strcmp(*(a), *(b)))
#define GenerateNegativeResponse(m, where, how) (word = "none")
static const char *ask(mDNS *m, DNSQuestion *q)
{
    const char *word = "asks on";
@CONDITION@
exit:
    return word;
}
int main(void)
{
    mDNS m = {"box.local."};
    DNSQuestion all[] = {{kDNSType_AAAA, 0, "box.local."}, {kDNSType_AAAA, 3, "box.local."}, {kDNSType_A, 0, "box.local."}, {kDNSType_AAAA, 0, "other.local."}};
    for (int k = 0; k < 4; k++) puts(ask(&m, &all[k]));
    return 0;
}
"""


class OwnName(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_each_address_is_known_on_its_interface_and_on_any(self) -> None:
        functions, start, change = PATCH.read_text().split("\n@@ ")[1:]
        added = "\n".join(
            line[1:] for line in functions.splitlines() if line.startswith("+")
        )
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / "own.c", Path(folder) / "own"
            source.write_text(CORE_C.replace("@FUNCTIONS@", added))
            subprocess.run(
                ["cc", "-fsanitize=address", "-o", program, source], check=True
            )
            done = subprocess.run(
                [program], capture_output=True, text=True, timeout=30, check=True
            )
        once = [
            "box.local. eth0 192.0.2.5",
            "box.local. any 192.0.2.5",
            "box.local. docker0 198.51.100.1",
            "box.local. any 198.51.100.1",
            "left 0",
        ]
        self.assertEqual(done.stdout.splitlines(), once * 2)
        # with the first list of interfaces, and anew with each later one
        self.assertIn("+    SetupOwnAddresses(m);", start)
        self.assertLess(
            change.index("+    ClearOwnAddresses(m);"),
            change.index("     ClearInterfaceList(m);"),
        )
        self.assertLess(
            change.index("     err = SetupInterfaceList(m);"),
            change.index("+    SetupOwnAddresses(m);"),
        )

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_a_question_for_its_ipv6_address_is_answered_at_once(self) -> None:
        added = "\n".join(
            line[1:]
            for line in NO_SIX.read_text().split("\n@@ ")[1].splitlines()
            if line.startswith("+")
        )
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder) / "ask.c", Path(folder) / "ask"
            source.write_text(ASK_C.replace("@CONDITION@", added))
            subprocess.run(["cc", "-o", program, source], check=True)
            done = subprocess.run(
                [program], capture_output=True, text=True, timeout=30, check=True
            )
        self.assertEqual(
            done.stdout.splitlines(), ["none", "none", "asks on", "asks on"]
        )


if __name__ == "__main__":
    unittest.main()
