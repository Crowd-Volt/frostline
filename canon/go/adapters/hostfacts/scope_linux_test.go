package hostfacts

import (
	"context"
	"encoding/json"
	"testing"

	"frostline/domain/model"
)

type scopeBook struct {
	noRunDocs
	records map[string]json.RawMessage
	owners  map[string]string
}

func (b scopeBook) Sessions(context.Context) (map[string]json.RawMessage, error) {
	return b.records, nil
}

func (b scopeBook) SessionDoc(_ context.Context, key string) ([]byte, bool, error) {
	doc, found := b.records[key]
	return doc, found, nil
}

func (b scopeBook) DeviceOwner(_ context.Context, device string) (string, bool, error) {
	owner, found := b.owners[device]
	return owner, found, nil
}

func (b scopeBook) RunOwner(_ context.Context, run string) (string, bool, error) {
	owner, found := b.owners["run:"+run]
	return owner, found, nil
}

func TestTimeScaleIsTheDeviceRecordsAndOneWithoutIt(t *testing.T) {
	t.Parallel()
	scope := &DeviceScope{Book: scopeBook{records: map[string]json.RawMessage{
		SoloSessionKey: json.RawMessage(`{"time_scale":{"n":3}}`), "slow": json.RawMessage(`{"time_scale":{"n":20}}`),
		"plain": json.RawMessage(`{"id":"r"}`),
	}}}
	for device, want := range map[string]model.TimeScale{"": 3, "slow": 20, "plain": 1, "nothing": 1} {
		if got, err := scope.TimeScale(t.Context(), device); err != nil || got != want {
			t.Fatalf("%q: %d, %v, want %d", device, got, err, want)
		}
	}
}
