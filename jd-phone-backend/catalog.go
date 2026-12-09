package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type catalog struct{ db *sql.DB }

type searchInput struct {
	Query         string   `json:"query,omitempty" jsonschema:"Space-separated title or brand keywords"`
	Brand         string   `json:"brand,omitempty" jsonschema:"Brand as recorded in the dataset, e.g. 华为 or HUAWEI"`
	Brands        []string `json:"brands,omitempty" jsonschema:"Match any of these brands"`
	ExcludeBrands []string `json:"exclude_brands,omitempty" jsonschema:"Exclude any of these brands"`
	IDs           []string `json:"ids,omitempty" jsonschema:"Restrict a search to these previously shown JD product IDs"`
	MinCents      *int64   `json:"min_cents,omitempty" jsonschema:"Inclusive minimum sampled price in CNY cents"`
	MaxCents      *int64   `json:"max_cents,omitempty" jsonschema:"Inclusive upper bound in CNY cents"`
	TargetCents   *int64   `json:"target_cents,omitempty" jsonschema:"Prefer prices closest to this amount in CNY cents"`
	Condition     string   `json:"condition,omitempty" jsonschema:"Requested condition new or used; missing title evidence stays unknown"`
	Limit         *int     `json:"limit,omitempty" jsonschema:"Maximum matches, from 1 to 50; default 10"`
}

type phone struct {
	ID                string `json:"id"`
	Title             string `json:"title"`
	Brand             string `json:"brand"`
	SampledPriceCents int64  `json:"sampled_price_cents"`
	TitleCondition    string `json:"title_condition,omitempty"`
}

type matches struct {
	Phones []phone `json:"phones"`
}

var newTitle = regexp.MustCompile("全新|未拆封|未激活")
var usedTitle = regexp.MustCompile("二手|翻新|官换|[0-9九八七]成新")

func titleCondition(title string) string {
	clean := strings.NewReplacer("非二手", "", "非全新", "", "以旧换新", "").Replace(title)
	newMarked, usedMarked := newTitle.MatchString(clean), usedTitle.MatchString(clean)
	if newMarked && !usedMarked {
		return "new"
	}
	if usedMarked && !newMarked {
		return "used"
	}
	return ""
}

func brandGroup(names []string, args *[]any) string {
	terms := []string{}
	for _, name := range names {
		name = strings.TrimSpace(name)
		if name == "" {
			continue
		}
		if name == "红米" || strings.EqualFold(name, "Redmi") {
			terms = append(terms, "(instr(brand,'小米') > 0 AND (instr(lower(title),'redmi') > 0 OR instr(title,'红米') > 0))")
			continue
		}
		if name == "苹果" {
			name = "Apple"
		}
		terms = append(terms, "instr(lower(brand),lower(?)) > 0")
		*args = append(*args, name)
	}
	return strings.Join(terms, " OR ")
}

func (c catalog) search(ctx context.Context, _ *mcp.CallToolRequest, in searchInput) (*mcp.CallToolResult, matches, error) {
	out := matches{Phones: []phone{}}
	limit := 10
	if in.Limit != nil {
		limit = *in.Limit
	}
	if limit < 1 || limit > 50 {
		return nil, out, errors.New("limit must be between 1 and 50")
	}
	query := "SELECT id,title,brand,sampled_price_cents FROM phones WHERE 1=1"
	args := []any{}
	if len(in.IDs) > 0 {
		if len(in.IDs) > 50 {
			return nil, out, errors.New("at most 50 IDs can be filtered")
		}
		query += " AND id IN (" + strings.TrimSuffix(strings.Repeat("?,", len(in.IDs)), ",") + ")"
		for _, id := range in.IDs {
			args = append(args, id)
		}
	}
	if in.MinCents != nil {
		if *in.MinCents < 0 || (in.MaxCents != nil && *in.MinCents > *in.MaxCents) {
			return nil, out, errors.New("invalid minimum sampled price")
		}
		query += " AND sampled_price_cents >= ?"
		args = append(args, *in.MinCents)
	}
	if in.MaxCents != nil {
		if *in.MaxCents < 0 {
			return nil, out, errors.New("max_cents must be nonnegative")
		}
		query += " AND sampled_price_cents <= ?"
		args = append(args, *in.MaxCents)
	}
	if brands := brandGroup(append(in.Brands, in.Brand), &args); brands != "" {
		query += " AND (" + brands + ")"
	}
	if excluded := brandGroup(in.ExcludeBrands, &args); excluded != "" {
		query += " AND NOT (" + excluded + ")"
	}
	for _, word := range strings.Fields(in.Query) {
		query += " AND instr(lower(title || ' ' || brand),lower(?)) > 0"
		args = append(args, word)
	}
	query += " ORDER BY "
	if in.TargetCents != nil {
		if *in.TargetCents < 0 {
			return nil, out, errors.New("invalid target price")
		}
		query += "abs(sampled_price_cents-?),"
		args = append(args, *in.TargetCents)
	}
	query += "sampled_price_cents,id"
	if in.Condition == "" {
		query += " LIMIT ?"
		args = append(args, limit)
	} else if in.Condition != "new" && in.Condition != "used" {
		return nil, out, errors.New("invalid condition")
	}
	rows, err := c.db.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, out, err
	}
	defer rows.Close()
	unknown := []phone{}
	for rows.Next() {
		var p phone
		if err := rows.Scan(&p.ID, &p.Title, &p.Brand, &p.SampledPriceCents); err != nil {
			return nil, out, err
		}
		p.TitleCondition = titleCondition(p.Title)
		if in.Condition != "" && p.TitleCondition != in.Condition {
			if p.TitleCondition == "" && len(unknown) < limit {
				unknown = append(unknown, p)
			}
			continue
		}
		out.Phones = append(out.Phones, p)
		if len(out.Phones) == limit {
			break
		}
	}
	out.Phones = append(out.Phones, unknown[:min(len(unknown), limit-len(out.Phones))]...)
	return nil, out, rows.Err()
}

type getInput struct {
	ID string `json:"id" jsonschema:"Exact JD product ID"`
}

type detail struct {
	phone
	URL   string            `json:"url"`
	Shop  string            `json:"shop"`
	Specs map[string]string `json:"specs"`
}

func (c catalog) get(ctx context.Context, _ *mcp.CallToolRequest, in getInput) (*mcp.CallToolResult, detail, error) {
	var d detail
	var raw string
	err := c.db.QueryRowContext(ctx, `SELECT id,title,brand,sampled_price_cents,url,shop,specs
		FROM phones WHERE id=?`, in.ID).Scan(&d.ID, &d.Title, &d.Brand, &d.SampledPriceCents, &d.URL, &d.Shop, &raw)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, d, fmt.Errorf("unknown JD product ID %q", in.ID)
	}
	if err != nil {
		return nil, d, err
	}
	d.TitleCondition = titleCondition(d.Title)
	err = json.Unmarshal([]byte(raw), &d.Specs)
	return nil, d, err
}
