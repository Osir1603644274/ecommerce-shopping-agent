package main

import (
	"context"
	"database/sql"
	"errors"
	"flag"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"runtime"

	"github.com/modelcontextprotocol/go-sdk/mcp"
	_ "modernc.org/sqlite"
)

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(args []string) error {
	if len(args) == 0 || (args[0] != "import" && args[0] != "serve") {
		return errors.New("usage: jd-phone-mcp import -csv-dir DIR [-db FILE] | serve [-db FILE]")
	}
	mode := args[0]
	flags := flag.NewFlagSet(mode, flag.ContinueOnError)
	path := flags.String("db", "jd-phones.db", "SQLite database file")
	var dir string
	if mode == "import" {
		flags.StringVar(&dir, "csv-dir", "", "directory with jd_phone_list.csv and jd_phone_detail.csv")
	}
	if err := flags.Parse(args[1:]); err != nil {
		return err
	}
	if flags.NArg() != 0 || (mode == "import" && dir == "") {
		return errors.New("check arguments; import requires -csv-dir DIR")
	}
	abs, err := filepath.Abs(*path)
	if err != nil {
		return err
	}
	file := filepath.ToSlash(abs)
	if runtime.GOOS == "windows" && len(file) > 1 && file[1] == ':' {
		file = "/" + file
	}
	uri := url.URL{Scheme: "file", Path: file}
	opts := uri.Query()
	opts.Set("_pragma", "busy_timeout(5000)")
	if mode == "serve" {
		opts.Set("mode", "ro")
	}
	uri.RawQuery = opts.Encode()
	db, err := sql.Open("sqlite", uri.String())
	if err != nil {
		return err
	}
	defer db.Close()
	ctx := context.Background()
	if mode == "import" {
		n, err := importCatalog(ctx, db, dir)
		if err == nil {
			fmt.Printf("Imported %d unique phones into %s\n", n, abs)
		}
		return err
	}
	var count int
	if err := db.QueryRowContext(ctx, "SELECT count(*) FROM phones").Scan(&count); err != nil {
		return fmt.Errorf("open catalog (run import first): %w", err)
	}
	server := mcp.NewServer(&mcp.Implementation{Name: "jd-phone-catalog", Version: "0.1.0"}, nil)
	c := catalog{db}
	mcp.AddTool(server, &mcp.Tool{Name: "search_phones", Description: "Search historical JD phones by keywords, included or excluded brands and sampled price range in CNY cents. Optional target price ranks by distance. Title condition may be unknown. Returns IDs, titles, brands and sampled prices."}, c.search)
	mcp.AddTool(server, &mcp.Tool{Name: "get_phone", Description: "Read one JD phone and its recorded specifications by the product ID returned by search_phones."}, c.get)
	return server.Run(ctx, &mcp.StdioTransport{})
}
