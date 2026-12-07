package main

import (
	"fmt"
	"os"
	"path/filepath"
	"time"
)

const runLockTimeout = time.Hour

func acquireRunLock(s settings) (func(), error) {
	if s.lockFile == "" {
		return nil, fmt.Errorf("BACKUP_LOCK_FILE is empty")
	}
	if err := os.MkdirAll(filepath.Dir(s.lockFile), 0o700); err != nil {
		return nil, fmt.Errorf("prepare service run lock: %w", err)
	}
	file, err := os.OpenFile(s.lockFile, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open service run lock: %w", err)
	}
	deadline := time.Now().Add(runLockTimeout)
	for {
		locked, err := tryFileLock(file)
		if err != nil {
			_ = file.Close()
			return nil, fmt.Errorf("acquire service run lock: %w", err)
		}
		if locked {
			return func() {
				_ = releaseFileLock(file)
				_ = file.Close()
			}, nil
		}
		if time.Now().After(deadline) {
			_ = file.Close()
			return nil, fmt.Errorf("timed out waiting for service run lock after %s", runLockTimeout)
		}
		time.Sleep(200 * time.Millisecond)
	}
}
