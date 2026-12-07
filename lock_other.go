//go:build !linux && !darwin && !dragonfly && !freebsd && !netbsd && !openbsd

package main

import (
	"fmt"
	"os"
)

func tryFileLock(file *os.File) (bool, error) {
	return false, fmt.Errorf("file locking is unsupported on this operating system")
}

func releaseFileLock(file *os.File) error { return nil }
