package main

import (
	"fmt"
	"sync"
	"testing"
)

func newStore(t *testing.T, dir string) *Store {
	st := &Store{}
	for i := range st.shards {
		st.shards[i].m = make(map[string][]byte)
	}
	gen, err := st.Recover(dir)
	if err != nil {
		t.Fatal(err)
	}
	if st.wal, err = openWAL(dir, gen, false); err != nil {
		t.Fatal(err)
	}
	st.wal.every = true
	return st
}

func TestConcurrentSameKeyAndRecovery(t *testing.T) {
	dir := t.TempDir()
	st := newStore(t, dir)
	var wg sync.WaitGroup
	for w := 0; w < 16; w++ {
		wg.Add(1)
		go func(w int) {
			defer wg.Done()
			for i := 0; i < 3000; i++ {
				key := fmt.Sprintf("k%d", i%20)
				if i%7 == 0 {
					st.Delete(key)
				} else {
					st.Put(key, []byte(fmt.Sprintf(`"w%d-%d"`, w, i)))
				}
			}
		}(w)
	}
	wg.Add(1)
	go func() {
		defer wg.Done()
		for i := 0; i < 5; i++ {
			if err := st.Snapshot(dir); err != nil {
				t.Error(err)
			}
		}
	}()
	wg.Wait()

	want := map[string]string{}
	for _, k := range st.Keys() {
		v, _ := st.Get(k)
		want[k] = string(v)
	}
	if int(st.count.Load()) != len(want) {
		t.Fatalf("count %d != %d keys", st.count.Load(), len(want))
	}
	st.wal.Close()

	again := newStore(t, dir)
	defer again.wal.Close()
	got := map[string]string{}
	for _, k := range again.Keys() {
		v, _ := again.Get(k)
		got[k] = string(v)
	}
	if fmt.Sprint(got) != fmt.Sprint(want) {
		t.Fatalf("recovered state differs:\n got %v\nwant %v", got, want)
	}
}

func TestExtractValue(t *testing.T) {
	cases := map[string]string{
		`{"value":"a"}`:               `"a"`,
		`{"value": {"n": 2}}`:         `{"n": 2}`,
		`{"value":1,"other":true}`:    `1`,
		"{\"value\":\n[1,\n2]}":       `[1,2]`,
		`{"value":"a","x":{"y":"}"}}`: `"a"`,
	}
	for body, want := range cases {
		got, err := extractValue([]byte(body))
		if err != nil || string(got) != want {
			t.Errorf("%s -> %s, %v (want %s)", body, got, err, want)
		}
	}
	for _, bad := range []string{`not json`, `{"nope":1}`, `[1]`, ``} {
		if _, err := extractValue([]byte(bad)); err == nil {
			t.Errorf("%q should be rejected", bad)
		}
	}
}