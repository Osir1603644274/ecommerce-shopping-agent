package main

import (
	"context"
	"database/sql"
	"os"
	"path/filepath"
	"testing"
)

// Exercise the extra header, duplicate SKU, yuan-to-cents conversion and atomic reimport.
func TestCatalogSnapshot(t *testing.T) {
	dir := t.TempDir()
	write := func(name, data string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, name), []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
	}
	write("jd_phone_detail.csv", "商品名称,商品编号,品牌,运行内存\n商品名称,商品编号,品牌\n样例手机,123,华为,8GB\n")
	list := "商品id,商品名称,详情链接,价格,店铺名称\n123,样例手机,example,10.05,样例店\n"
	write("jd_phone_list.csv", list+"123,另一个标题,example,10.05,样例店\n")
	db, err := sql.Open("sqlite", filepath.Join(dir, "catalog.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	ctx := context.Background()
	if n, err := importCatalog(ctx, db, dir); err != nil || n != 1 {
		t.Fatalf("import: count=%d, err=%v", n, err)
	}
	write("jd_phone_list.csv", list+"999,缺规格,example,9.99,样例店\n")
	if _, err := importCatalog(ctx, db, dir); err == nil {
		t.Fatal("incomplete snapshot accepted")
	}
	c := catalog{db}
	for _, tc := range []struct {
		cents int64
		count int
	}{{1005, 1}, {1004, 0}, {0, 0}} {
		_, got, err := c.search(ctx, nil, searchInput{Brand: "华为", MaxCents: &tc.cents})
		if err != nil || len(got.Phones) != tc.count {
			t.Fatalf("search max_cents=%d: %+v, err=%v", tc.cents, got, err)
		}
	}
	_, got, err := c.get(ctx, nil, getInput{ID: "123"})
	if err != nil || got.Title != "样例手机" || got.Specs["运行内存"] != "8GB" {
		t.Fatalf("detail: %+v, err=%v", got, err)
	}
}

func TestNativeFiltersBeforeResultLimit(t *testing.T) {
	db, err := sql.Open("sqlite", filepath.Join(t.TempDir(), "filters.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec(`CREATE TABLE phones(id TEXT, title TEXT, brand TEXT, sampled_price_cents INTEGER);
		INSERT INTO phones VALUES
		('1','A 手机','华为',90000), ('2','B 手机','Apple',100000),
		('3','C 二手手机','华为',120000), ('4','D 手机','小米',140000),
		('5','E 全新手机','华为',170000), ('6','F 全新手机','小米',210000)`)
	if err != nil {
		t.Fatal(err)
	}
	lo, hi, target := int64(100000), int64(200000), int64(142000)
	limit := 1
	in := searchInput{MinCents: &lo, MaxCents: &hi, TargetCents: &target, Limit: &limit,
		Brands: []string{"Apple", "华为", "小米"}, ExcludeBrands: []string{"苹果"}}
	check := func(want string) {
		t.Helper()
		_, result, err := (catalog{db}).search(context.Background(), nil, in)
		if err != nil || len(result.Phones) != 1 || result.Phones[0].ID != want {
			t.Fatalf("expected %s, got %+v, err=%v", want, result, err)
		}
	}
	check("4")
	in.Condition = "new"
	check("5")
	in.IDs = []string{"3", "4"}
	check("4") // Unknown condition remains distinguishable from an explicit conflict.
	in.Condition = "used"
	check("3")
}
