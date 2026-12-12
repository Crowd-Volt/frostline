package workspacetest

import (
	"os"
	"path/filepath"
	"strconv"
	"testing"

	"golang.org/x/sys/unix"
)

// HidepidProc is HostProc mounted with hidepid=noaccess (as /etc/fstab can mount the box's /proc): the workspace check refuses it
// with the administrator's fix, hidepid=invisible.
func HidepidProc(t *testing.T) string {
	t.Helper()
	proc := HostProc(t)
	var st unix.Statx_t
	if err := unix.Statx(unix.AT_FDCWD, proc, 0, unix.STATX_MNT_ID, &st); err != nil {
		t.Fatal(err)
	}
	mounts := "24 1 0:19 / / rw - overlay overlay rw\n" + strconv.FormatUint(st.Mnt_id, 10) + " 24 0:64 / " + proc +
		" rw,nosuid - proc proc rw,hidepid=noaccess\n"
	for name, text := range map[string]string{"mountinfo": mounts, "gid_map": "         0          0 4294967295\n"} {
		if err := os.WriteFile(filepath.Join(proc, "self", name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return proc
}
