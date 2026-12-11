package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

const (
	maxKeyLength  = 256
	maxBodySize   = 1 << 20
	maxHeaderSize = 16 << 10
	numShards     = 256
)

type shard struct {
	sync.RWMutex
	m map[string][]byte
}

type Store struct {
	shards [numShards]shard
	wal    *WAL
	count  atomic.Int64
}

func fnv32(s string) uint32 {
	h := uint32(2166136261)
	for i := 0; i < len(s); i++ {
		h ^= uint32(s[i])
		h *= 16777619
	}
	return h
}

func (s *Store) shardFor(key string) *shard { return &s.shards[fnv32(key)%numShards] }

func (s *Store) Get(key string) ([]byte, bool) {
	sh := s.shardFor(key)
	sh.RLock()
	v, ok := sh.m[key]
	sh.RUnlock()
	return v, ok
}

func (s *Store) Put(key string, value []byte) (bool, error) {
	sh := s.shardFor(key)
	sh.Lock()
	defer sh.Unlock()
	if s.wal != nil {
		if err := s.wal.Append('P', key, value); err != nil {
			return false, err
		}
	}
	_, existed := sh.m[key]
	sh.m[key] = value
	if !existed {
		s.count.Add(1)
	}
	return existed, nil
}

func (s *Store) Delete(key string) (bool, error) {
	sh := s.shardFor(key)
	sh.Lock()
	defer sh.Unlock()
	if _, ok := sh.m[key]; !ok {
		return false, nil
	}
	if s.wal != nil {
		if err := s.wal.Append('D', key, nil); err != nil {
			return false, err
		}
	}
	delete(sh.m, key)
	s.count.Add(-1)
	return true, nil
}

func (s *Store) Keys() []string {
	var keys []string
	for i := range s.shards {
		sh := &s.shards[i]
		sh.RLock()
		for k := range sh.m {
			keys = append(keys, k)
		}
		sh.RUnlock()
	}
	sort.Strings(keys)
	return keys
}

type WAL struct {
	mu    sync.Mutex
	dir   string
	gen   int
	file  *os.File
	buf   *bufio.Writer
	fsync bool
	every bool
	err   error
}

func walPath(dir string, gen int) string { return filepath.Join(dir, fmt.Sprintf("wal-%d.log", gen)) }

func openWAL(dir string, gen int, fsync bool) (*WAL, error) {
	f, err := os.OpenFile(walPath(dir, gen), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return nil, err
	}
	return &WAL{dir: dir, gen: gen, file: f, buf: bufio.NewWriterSize(f, 1<<20), fsync: fsync}, nil
}

func (w *WAL) Append(op byte, key string, value []byte) error {
	var stamp [24]byte
	ts := strconv.AppendInt(stamp[:0], time.Now().UnixNano(), 10)
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.err != nil {
		return w.err
	}
	w.buf.WriteByte(op)
	w.buf.WriteByte('\t')
	w.buf.Write(ts)
	w.buf.WriteByte('\t')
	writeJSONString(w.buf, key)
	if op == 'P' {
		w.buf.WriteByte('\t')
		w.buf.Write(value)
	}
	if err := w.buf.WriteByte('\n'); err != nil {
		w.err = err
		return err
	}
	if w.every {
		if err := w.buf.Flush(); err != nil {
			w.err = err
			return err
		}
	}
	return nil
}

func (w *WAL) Flush() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.buf.Buffered() == 0 {
		return w.err
	}
	if err := w.buf.Flush(); err != nil {
		w.err = err
		return err
	}
	if w.fsync {
		return w.file.Sync()
	}
	return nil
}

func (w *WAL) Rotate() (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if err := w.buf.Flush(); err != nil {
		return 0, err
	}
	w.file.Sync()
	w.file.Close()
	f, err := os.OpenFile(walPath(w.dir, w.gen+1), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		w.err = err
		return 0, err
	}
	w.gen++
	w.file = f
	w.buf.Reset(f)
	return w.gen, nil
}

func (w *WAL) Close() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.buf.Flush()
	w.file.Sync()
	return w.file.Close()
}

var snapMu sync.Mutex

func (s *Store) Snapshot(dir string) error {
	snapMu.Lock()
	defer snapMu.Unlock()
	gen, err := s.wal.Rotate()
	if err != nil {
		return err
	}
	tmp := filepath.Join(dir, "snapshot.dat.tmp")
	f, err := os.Create(tmp)
	if err != nil {
		return err
	}
	bw := bufio.NewWriterSize(f, 1<<20)
	fmt.Fprintf(bw, "GEN %d\n", gen)
	n := 0
	for i := range s.shards {
		sh := &s.shards[i]
		sh.RLock()
		for k, v := range sh.m {
			writeJSONString(bw, k)
			bw.WriteByte('\t')
			bw.Write(v)
			bw.WriteByte('\n')
			n++
		}
		sh.RUnlock()
	}
	if err := bw.Flush(); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	f.Close()
	if err := os.Rename(tmp, filepath.Join(dir, "snapshot.dat")); err != nil {
		return err
	}
	for _, g := range walGens(dir) {
		if g < gen {
			os.Remove(walPath(dir, g))
		}
	}
	log.Printf("snapshot saved: %d keys (log generation %d)", n, gen)
	return nil
}

func walGens(dir string) []int {
	entries, _ := os.ReadDir(dir)
	var gens []int
	for _, e := range entries {
		name := e.Name()
		if strings.HasPrefix(name, "wal-") && strings.HasSuffix(name, ".log") {
			if g, err := strconv.Atoi(name[4 : len(name)-4]); err == nil {
				gens = append(gens, g)
			}
		}
	}
	sort.Ints(gens)
	return gens
}

func (s *Store) Recover(dir string) (int, error) {
	start := 1
	if f, err := os.Open(filepath.Join(dir, "snapshot.dat")); err == nil {
		sc := bufio.NewScanner(f)
		sc.Buffer(make([]byte, 64<<10), 4*maxBodySize)
		if sc.Scan() {
			fmt.Sscanf(sc.Text(), "GEN %d", &start)
		}
		for sc.Scan() {
			k, v, ok := splitKV(sc.Bytes())
			if ok {
				s.rawPut(k, v)
			}
		}
		f.Close()
		if err := sc.Err(); err != nil {
			return 0, fmt.Errorf("reading snapshot: %w", err)
		}
	}
	last := start - 1
	for _, g := range walGens(dir) {
		if g < start {
			os.Remove(walPath(dir, g))
			continue
		}
		if err := s.replay(walPath(dir, g)); err != nil {
			return 0, err
		}
		last = g
	}
	return last + 1, nil
}

func (s *Store) replay(path string) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64<<10), 4*maxBodySize)
	bad := 0
	for sc.Scan() {
		line := sc.Bytes()
		parts := bytes.SplitN(line, []byte{'\t'}, 4)
		if len(parts) < 3 {
			bad++
			continue
		}
		var key string
		if json.Unmarshal(parts[2], &key) != nil {
			bad++
			continue
		}
		switch {
		case parts[0][0] == 'P' && len(parts) == 4 && json.Valid(parts[3]):
			s.rawPut(key, append([]byte(nil), parts[3]...))
		case parts[0][0] == 'D':
			sh := s.shardFor(key)
			if _, ok := sh.m[key]; ok {
				delete(sh.m, key)
				s.count.Add(-1)
			}
		default:
			bad++
		}
	}
	if bad > 0 {
		log.Printf("warning: skipped %d broken line(s) in %s", bad, path)
	}
	return sc.Err()
}

func splitKV(line []byte) (string, []byte, bool) {
	i := bytes.IndexByte(line, '\t')
	if i < 0 {
		return "", nil, false
	}
	var key string
	if json.Unmarshal(line[:i], &key) != nil || !json.Valid(line[i+1:]) {
		return "", nil, false
	}
	return key, append([]byte(nil), line[i+1:]...), true
}

func (s *Store) rawPut(key string, v []byte) {
	sh := s.shardFor(key)
	if _, ok := sh.m[key]; !ok {
		s.count.Add(1)
	}
	sh.m[key] = v
}

type AccessLog struct {
	mu  sync.Mutex
	buf *bufio.Writer
}

func (a *AccessLog) Record(method, key string, status int) {
	if a == nil {
		return
	}
	var line [64]byte
	b := time.Now().AppendFormat(line[:0], "2006-01-02T15:04:05.000000Z07:00")
	a.mu.Lock()
	a.buf.Write(b)
	a.buf.WriteByte(' ')
	a.buf.WriteString(method)
	a.buf.WriteByte(' ')
	a.buf.WriteString(strconv.Quote(key))
	a.buf.WriteByte(' ')
	a.buf.WriteString(strconv.Itoa(status))
	a.buf.WriteByte('\n')
	a.mu.Unlock()
}

func (a *AccessLog) Flush() {
	if a == nil {
		return
	}
	a.mu.Lock()
	a.buf.Flush()
	a.mu.Unlock()
}

var reasons = map[int]string{200: "OK", 201: "Created", 400: "Bad Request", 404: "Not Found",
	405: "Method Not Allowed", 413: "Payload Too Large", 500: "Internal Server Error"}

type server struct {
	store  *Store
	nodeID string
	access *AccessLog
}

type conn struct {
	srv  *server
	c    net.Conn
	r    *bufio.Reader
	w    *bufio.Writer
	body []byte
	out  []byte
}

var errBadRequest = errors.New("bad request")

func (s *server) handleConn(nc net.Conn) {
	defer nc.Close()
	if tc, ok := nc.(*net.TCPConn); ok {
		tc.SetNoDelay(true)
	}
	c := &conn{srv: s, c: nc, r: bufio.NewReaderSize(nc, 16<<10), w: bufio.NewWriterSize(nc, 16<<10)}
	for {
		keepAlive, err := c.serveOne()
		if err != nil || !keepAlive {
			c.w.Flush()
			return
		}
		if c.r.Buffered() == 0 {
			if err := c.w.Flush(); err != nil {
				return
			}
		}
	}
}

func asciiEqualFold(a []byte, b string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := 0; i < len(a); i++ {
		x := a[i]
		if 'A' <= x && x <= 'Z' {
			x += 'a' - 'A'
		}
		if x != b[i] {
			return false
		}
	}
	return true
}

func (c *conn) serveOne() (bool, error) {
	line, err := c.r.ReadSlice('\n')
	if err != nil {
		return false, err
	}
	line = bytes.TrimRight(line, "\r\n")
	sp1 := bytes.IndexByte(line, ' ')
	sp2 := bytes.LastIndexByte(line, ' ')
	if sp1 <= 0 || sp2 <= sp1 {
		c.writeError(400, "Malformed HTTP request.", false)
		return false, nil
	}
	method := string(line[:sp1])
	target := string(line[sp1+1 : sp2])
	keepAlive := !bytes.EqualFold(line[sp2+1:], []byte("HTTP/1.0"))

	length, chunked, expect := 0, false, false
	headerBytes := 0
	for {
		h, err := c.r.ReadSlice('\n')
		if err != nil {
			return false, err
		}
		headerBytes += len(h)
		if headerBytes > maxHeaderSize {
			c.writeError(400, "Request headers too large.", false)
			return false, nil
		}
		h = bytes.TrimRight(h, "\r\n")
		if len(h) == 0 {
			break
		}
		colon := bytes.IndexByte(h, ':')
		if colon < 0 {
			continue
		}
		name, value := h[:colon], bytes.TrimSpace(h[colon+1:])
		switch {
		case asciiEqualFold(name, "content-length"):
			n, err := strconv.Atoi(string(value))
			if err != nil || n < 0 {
				c.writeError(400, "Malformed HTTP request.", false)
				return false, nil
			}
			length = n
		case asciiEqualFold(name, "connection"):
			if asciiEqualFold(value, "close") {
				keepAlive = false
			} else if asciiEqualFold(value, "keep-alive") {
				keepAlive = true
			}
		case asciiEqualFold(name, "transfer-encoding"):
			chunked = bytes.Contains(bytes.ToLower(value), []byte("chunked"))
		case asciiEqualFold(name, "expect"):
			expect = asciiEqualFold(value, "100-continue")
		}
	}
	if chunked {
		c.writeError(400, "Chunked bodies are not supported; send Content-Length.", false)
		return false, nil
	}
	if length > maxBodySize {
		c.writeError(413, "Request body is larger than 1 MiB.", false)
		return false, nil
	}
	if expect && length > 0 {
		c.w.WriteString("HTTP/1.1 100 Continue\r\n\r\n")
		c.w.Flush()
	}
	if cap(c.body) < length {
		c.body = make([]byte, length)
	}
	body := c.body[:length]
	if _, err := io.ReadFull(c.r, body); err != nil {
		return false, err
	}
	c.handle(method, target, body, keepAlive)
	return keepAlive, nil
}

func (c *conn) handle(method, target string, body []byte, keepAlive bool) {
	s := c.srv
	path := target
	if i := strings.IndexByte(path, '?'); i >= 0 {
		path = path[:i]
	}
	if strings.IndexByte(path, '%') >= 0 {
		p, err := url.PathUnescape(path)
		if err != nil {
			c.writeError(400, "Malformed URL encoding in key.", keepAlive)
			return
		}
		path = p
	}

	if path == "/" {
		if method != "GET" {
			c.writeError(405, "Use GET on /.", keepAlive)
			return
		}
		out := append(c.out[:0], `{"status":"running","node":`...)
		out = appendJSONString(out, s.nodeID)
		out = append(out, `,"keys":`...)
		out = strconv.AppendInt(out, s.store.count.Load(), 10)
		out = append(out, '}')
		c.writeJSON(200, out, keepAlive)
		return
	}
	if path == "/admin/keys" {
		keys := s.store.Keys()
		b, _ := json.Marshal(map[string]any{"node": s.nodeID, "count": len(keys), "keys": keys})
		c.writeJSON(200, b, keepAlive)
		return
	}

	key := path[1:]
	if len(key) == 0 || len(key) > maxKeyLength || strings.IndexByte(key, '/') >= 0 {
		c.writeError(400, fmt.Sprintf("Key must be between 1 and %d characters, with no '/'.", maxKeyLength), keepAlive)
		return
	}

	switch method {
	case "GET":
		v, ok := s.store.Get(key)
		if !ok {
			s.access.Record(method, key, 404)
			c.writeError(404, "Key '"+key+"' does not exist.", keepAlive)
			return
		}
		out := append(c.out[:0], `{"key":`...)
		out = appendJSONString(out, key)
		out = append(out, `,"value":`...)
		out = append(out, v...)
		out = append(out, '}')
		c.out = out
		s.access.Record(method, key, 200)
		c.writeJSON(200, out, keepAlive)

	case "PUT", "POST":
		value, err := extractValue(body)
		if err != nil {
			s.access.Record(method, key, 400)
			c.writeError(400, err.Error(), keepAlive)
			return
		}
		existed, err := s.store.Put(key, value)
		if err != nil {
			log.Printf("storage write failed for key %q: %v", key, err)
			c.writeError(500, "The value could not be saved.", keepAlive)
			return
		}
		status, op := 201, "created"
		if existed {
			status, op = 200, "updated"
		}
		out := append(c.out[:0], `{"key":`...)
		out = appendJSONString(out, key)
		out = append(out, `,"operation":"`...)
		out = append(out, op...)
		out = append(out, `"}`...)
		c.out = out
		s.access.Record(method, key, status)
		c.writeJSON(status, out, keepAlive)

	case "DELETE":
		ok, err := s.store.Delete(key)
		if err != nil {
			c.writeError(500, "The delete could not be saved.", keepAlive)
			return
		}
		if !ok {
			s.access.Record(method, key, 404)
			c.writeError(404, "Key '"+key+"' does not exist.", keepAlive)
			return
		}
		out := append(c.out[:0], `{"key":`...)
		out = appendJSONString(out, key)
		out = append(out, `,"deleted":true}`...)
		c.out = out
		s.access.Record(method, key, 200)
		c.writeJSON(200, out, keepAlive)

	default:
		c.writeError(405, "Method "+method+" is not supported.", keepAlive)
	}
}

func extractValue(body []byte) ([]byte, error) {
	b := bytes.TrimSpace(body)
	const prefix = `{"value":`
	if bytes.HasPrefix(b, []byte(prefix)) && len(b) > len(prefix)+1 && b[len(b)-1] == '}' {
		raw := bytes.TrimSpace(b[len(prefix) : len(b)-1])
		if len(raw) > 0 && json.Valid(raw) && !bytes.ContainsAny(raw, "\t\r\n") {
			return append([]byte(nil), raw...), nil
		}
	}
	var obj map[string]json.RawMessage
	if err := json.Unmarshal(body, &obj); err != nil {
		return nil, errors.New("Request body must be a JSON object containing 'value'.")
	}
	raw, ok := obj["value"]
	if !ok {
		return nil, errors.New("Request body must be a JSON object containing 'value'.")
	}
	var compact bytes.Buffer
	if err := json.Compact(&compact, raw); err != nil {
		return nil, errors.New("Request body must be JSON.")
	}
	return compact.Bytes(), nil
}

func (c *conn) writeJSON(status int, body []byte, keepAlive bool) {
	w := c.w
	w.WriteString("HTTP/1.1 ")
	w.WriteString(strconv.Itoa(status))
	w.WriteByte(' ')
	w.WriteString(reasons[status])
	w.WriteString("\r\nContent-Type: application/json\r\nContent-Length: ")
	w.WriteString(strconv.Itoa(len(body)))
	if !keepAlive {
		w.WriteString("\r\nConnection: close")
	}
	w.WriteString("\r\n\r\n")
	w.Write(body)
}

func (c *conn) writeError(status int, message string, keepAlive bool) {
	out := append(c.out[:0], `{"error":`...)
	out = appendJSONString(out, reasons[status])
	out = append(out, `,"message":`...)
	out = appendJSONString(out, message)
	out = append(out, '}')
	c.out = out
	c.writeJSON(status, out, keepAlive)
}

func appendJSONString(dst []byte, s string) []byte {
	for i := 0; i < len(s); i++ {
		ch := s[i]
		if ch < 0x20 || ch == '"' || ch == '\\' || ch >= 0x80 {
			b, _ := json.Marshal(s)
			return append(dst, b...)
		}
	}
	dst = append(dst, '"')
	dst = append(dst, s...)
	return append(dst, '"')
}

func writeJSONString(w *bufio.Writer, s string) {
	var tmp [300]byte
	w.Write(appendJSONString(tmp[:0], s))
}

func main() {
	host := flag.String("host", "127.0.0.1", "address to listen on (0.0.0.0 for all)")
	port := flag.Int("port", 8080, "port to listen on")
	nodeID := flag.String("node-id", "", "name of this node (default store-<port>)")
	dataDir := flag.String("data-dir", "data", "folder for the log and snapshot")
	snapSec := flag.Float64("snapshot-sec", 30, "seconds between snapshots (0 = only on shutdown)")
	flushMs := flag.Int("flush-ms", 0, "0 = hand every write to the OS at once (survives a killed process); "+
		"N = group commit every N ms (faster writes, a crash can lose the last N ms)")
	fsync := flag.Bool("fsync", false, "fsync the log at every flush (slower, survives power loss)")
	accessLog := flag.String("access-log", "", "file to record every GET/PUT/DELETE with a timestamp")
	cpus := flag.Int("cpus", 0, "CPU cores this node may use (0 = all)")
	flag.Parse()
	if *nodeID == "" {
		*nodeID = fmt.Sprintf("store-%d", *port)
	}
	if *cpus > 0 {
		runtime.GOMAXPROCS(*cpus)
	}
	log.SetFlags(log.LstdFlags | log.Lmicroseconds)
	log.SetPrefix(*nodeID + " ")

	if err := os.MkdirAll(*dataDir, 0o755); err != nil {
		log.Fatal(err)
	}
	st := &Store{}
	for i := range st.shards {
		st.shards[i].m = make(map[string][]byte)
	}
	gen, err := st.Recover(*dataDir)
	if err != nil {
		log.Fatalf("recovery failed: %v", err)
	}
	st.wal, err = openWAL(*dataDir, gen, *fsync)
	if err != nil {
		log.Fatal(err)
	}
	st.wal.every = *flushMs <= 0

	var access *AccessLog
	if *accessLog != "" {
		f, err := os.OpenFile(*accessLog, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
		if err != nil {
			log.Fatal(err)
		}
		access = &AccessLog{buf: bufio.NewWriterSize(f, 1<<20)}
	}

	ln, err := net.Listen("tcp", net.JoinHostPort(*host, strconv.Itoa(*port)))
	if err != nil {
		log.Fatal(err)
	}
	srv := &server{store: st, nodeID: *nodeID, access: access}

	stop := make(chan struct{})
	var bg sync.WaitGroup
	bg.Add(1)
	go func() {
		defer bg.Done()
		flush := time.NewTicker(time.Duration(max(10, *flushMs)) * time.Millisecond)
		defer flush.Stop()
		var snap <-chan time.Time
		if *snapSec > 0 {
			t := time.NewTicker(time.Duration(*snapSec * float64(time.Second)))
			defer t.Stop()
			snap = t.C
		}
		for {
			select {
			case <-stop:
				return
			case <-flush.C:
				if err := st.wal.Flush(); err != nil {
					log.Printf("log flush failed: %v", err)
				}
				access.Flush()
			case <-snap:
				if err := st.Snapshot(*dataDir); err != nil {
					log.Printf("snapshot failed: %v", err)
				}
			}
		}
	}()

	go func() {
		for {
			nc, err := ln.Accept()
			if err != nil {
				if errors.Is(err, net.ErrClosed) {
					return
				}
				log.Printf("accept: %v", err)
				time.Sleep(10 * time.Millisecond)
				continue
			}
			go srv.handleConn(nc)
		}
	}()
	log.Printf("listening on %s:%d (%d keys loaded, %d cores)", *host, *port, st.count.Load(), runtime.GOMAXPROCS(0))

	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGINT, syscall.SIGTERM)
	<-sig
	log.Printf("shutting down")
	ln.Close()
	close(stop)
	bg.Wait()
	if err := st.Snapshot(*dataDir); err != nil {
		log.Printf("final snapshot failed: %v", err)
	}
	st.wal.Close()
	access.Flush()
	log.Printf("stopped")
}