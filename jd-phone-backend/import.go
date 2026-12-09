package main

import (
	"context"
	"database/sql"
	"encoding/csv"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
)

var skuPattern = regexp.MustCompile("^[0-9]+$")
var pricePattern = regexp.MustCompile("^[0-9]+([.][0-9]{1,2})?$")

func priceCents(s string) (int64, error) {
	if !pricePattern.MatchString(s) {
		return 0, fmt.Errorf("invalid CNY price %q", s)
	}
	whole, fraction, _ := strings.Cut(s, ".")
	return strconv.ParseInt(whole+(fraction + "00")[:2], 10, 64)
}

func readCSV(path string, required []string, visit func(map[string]string) error) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	r := csv.NewReader(f)
	r.FieldsPerRecord = -1
	header, err := r.Read()
	if err != nil {
		return fmt.Errorf("%s: %w", path, err)
	}
	header[0] = strings.TrimPrefix(header[0], "\uFEFF")
	columns := map[string]bool{}
	for _, name := range header {
		columns[name] = true
	}
	for _, name := range required {
		if !columns[name] {
			return fmt.Errorf("%s: missing column %s", path, name)
		}
	}
	for i := 2; ; i++ {
		row, err := r.Read()
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return fmt.Errorf("%s row %d: %w", path, i, err)
		}
		// The detail export has a second, shorter header before the actual 19-column rows.
		if i == 2 && len(row) >= 2 && row[0] == "商品名称" && row[1] == "商品编号" {
			continue
		}
		if len(row) != len(header) {
			return fmt.Errorf("%s row %d: expected %d columns, got %d", path, i, len(header), len(row))
		}
		values := make(map[string]string, len(row))
		for j, cell := range row {
			values[header[j]] = strings.TrimSpace(cell)
		}
		if err := visit(values); err != nil {
			return fmt.Errorf("%s row %d: %w", path, i, err)
		}
	}
}

func importCatalog(ctx context.Context, db *sql.DB, dir string) (int, error) {
	details := map[string]map[string]string{}
	err := readCSV(filepath.Join(dir, "jd_phone_detail.csv"), []string{"商品编号", "商品名称", "品牌"}, func(row map[string]string) error {
		id := row["商品编号"]
		if !skuPattern.MatchString(id) {
			return fmt.Errorf("invalid product ID %q", id)
		}
		if _, exists := details[id]; !exists {
			delete(row, "商品编号")
			for name, value := range row {
				if value == "" || strings.EqualFold(value, "null") {
					delete(row, name)
				}
			}
			details[id] = row
		}
		return nil
	})
	if err != nil {
		return 0, err
	}
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback()
	_, err = tx.ExecContext(ctx, `CREATE TABLE IF NOT EXISTS phones (
		id TEXT PRIMARY KEY, title TEXT NOT NULL, brand TEXT NOT NULL, sampled_price_cents INTEGER NOT NULL,
		url TEXT NOT NULL, shop TEXT NOT NULL, specs TEXT NOT NULL
	); DELETE FROM phones`)
	if err != nil {
		return 0, err
	}
	seen := map[string]bool{}
	required := []string{"商品id", "商品名称", "详情链接", "价格", "店铺名称"}
	err = readCSV(filepath.Join(dir, "jd_phone_list.csv"), required, func(row map[string]string) error {
		id := row["商品id"]
		specs, exists := details[id]
		if !exists || row["商品名称"] == "" {
			return fmt.Errorf("missing detail or title for ID %q", id)
		}
		if seen[id] {
			return nil
		}
		price, err := priceCents(row["价格"])
		if err != nil {
			return err
		}
		raw, err := json.Marshal(specs)
		if err != nil {
			return err
		}
		_, err = tx.ExecContext(ctx, `INSERT INTO phones(id,title,brand,sampled_price_cents,url,shop,specs)
			VALUES(?,?,?,?,?,?,?)`, id, row["商品名称"], specs["品牌"], price, row["详情链接"], row["店铺名称"], string(raw))
		seen[id] = true
		return err
	})
	if err != nil {
		return 0, err
	}
	if len(seen) == 0 || len(seen) != len(details) {
		return 0, errors.New("expected matching, non-empty product IDs in both files")
	}
	return len(seen), tx.Commit()
}
