package com.example.locallife.browsercommerce;

import com.example.locallife.identity.BrowserSessionService;
import com.example.locallife.ordering.OrderPageService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.*;

/** Browser cookie boundary. Domain rules remain in the existing Java services. */
@RestController
@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(name="local-life.browser.enabled",havingValue="true")
@RequestMapping("/api/browser")
public class BrowserBusinessController {
    private final BrowserSessionService sessions;
    private final TransactionBackendClient backend;
    private final Optional<OrderPageService> pages;
    private final ObjectMapper json;
    public BrowserBusinessController(BrowserSessionService sessions, TransactionBackendClient backend,
                                     Optional<OrderPageService> pages, ObjectMapper json) {
        this.sessions = sessions;
        this.backend = backend;
        this.pages = pages;
        this.json = json;
    }
    private JsonNode call(HttpServletRequest request,String method,String path,JsonNode body) {
        var session=sessions.require(request);
        return browserIds(backend.request(method,path,session.accessToken(),body,
            request.getHeader("Idempotency-Key"),Map.of(),Duration.ofSeconds(5)));
    }
    static void id(String value) {
        if(!value.matches("[A-Za-z0-9_-]{1,80}")) throw new ResponseStatusException(HttpStatus.BAD_REQUEST,"invalid reference");
    }
    private String query(HttpServletRequest request, Set<String> allowed) {
        var parts=new ArrayList<String>();
        request.getParameterMap().forEach((key,values)->{
            validateQueryParameter(key, values, allowed);
            parts.add(URLEncoder.encode(key,StandardCharsets.UTF_8)+"="+URLEncoder.encode(values[0],StandardCharsets.UTF_8));
        });
        return parts.isEmpty()?"":"?"+String.join("&",parts);
    }

    private static void validateQueryParameter(String key, String[] values, Set<String> allowed) {
        if (!allowed.contains(key) || values.length != 1 || values[0].length() > 512) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "invalid query parameter");
        }
    }

    @GetMapping("/orders/page")
    public ResponseEntity<JsonNode> orders(HttpServletRequest request) {
        String rawSize = request.getParameter("size");
        int size = 20;
        if (rawSize != null) {
            size = rawSize.matches("[0-9]{1,3}") ? Integer.parseInt(rawSize) : 0;
            if (size < 1 || size > 100) {
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "size must be between 1 and 100");
            }
        }
        String status = request.getParameter("status");
        if (status != null && status.length() > 32) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "invalid order status");
        }
        var allowed = Set.of("size", "status", "cursor");
        request.getParameterMap().forEach((key, values) -> validateQueryParameter(key, values, allowed));

        var session = sessions.require(request);
        try {
            if (pages.isEmpty()) {
                var page = backend.request("GET", "/api/orders/page" + query(request, allowed),
                        session.accessToken(), null, null, Map.of(), Duration.ofSeconds(5));
                return ResponseEntity.ok(browserIds(page));
            }
            var page = pages.get().page(session.userId(), size, status, request.getParameter("cursor"));
            return ResponseEntity.ok(browserIds(json.valueToTree(page)));
        } catch (ResponseStatusException error) {
            var body = json.createObjectNode()
                    .put("detail", error.getReason())
                    .put("message", error.getReason())
                    .put("uncertain", false);
            return ResponseEntity.status(error.getStatusCode()).body(body);
        }
    }
    @GetMapping("/orders/{reference}")
    public JsonNode order(@PathVariable String reference,HttpServletRequest request) {
        id(reference); query(request,Set.of()); return call(request,"GET","/api/orders/"+reference,null);
    }
    @PostMapping("/payments/{reference}/simulate-success")
    public JsonNode simulate(@PathVariable String reference,HttpServletRequest request) {
        id(reference); var out=json.createObjectNode();
        out.put("success",true); out.set("data",call(request,"POST","/api/payments/"+reference+"/simulate-success",null));
        out.putArray("executionPath").addObject().put("stage","Java PaymentController").put("status","simulator_called");
        return out;
    }
    @PostMapping("/workspace/refunds/{reference}/simulate-success")
    public JsonNode simulateRefund(@PathVariable String reference,HttpServletRequest request) {
        id(reference); return call(request,"POST","/api/payments/partial-refunds/"+reference+"/simulate-success",null);
    }
    @GetMapping("/workspace/orders/{reference}/after-sales")
    public JsonNode afterSales(@PathVariable String reference,HttpServletRequest request) {
        id(reference); var out=json.createObjectNode();
        var order=call(request,"GET","/api/orders/"+reference,null); out.set("order",order);
        out.set("balance",call(request,"GET","/api/payments/orders/"+reference+"/refund-balance",null));
        // Existing orders may have no fulfillment record. The domain endpoint decides.
        try {out.set("fulfillment",call(request,"GET","/api/orders/"+reference+"/fulfillment",null));}
        catch(TransactionBackendClient.Failure e) {if(e.status!=404)throw e;out.putNull("fulfillment");}
        out.putNull("remainingSeconds");
        if("PENDING_PAYMENT".equals(order.path("status").asText())&&!order.path("expiresAt").isMissingNode()) {
            var expiry=LocalDateTime.parse(order.path("expiresAt").asText()).toInstant(ZoneOffset.UTC);
            out.put("remainingSeconds",Math.max(0,Duration.between(Instant.now(),expiry).getSeconds()));
        }
        return out;
    }
    @GetMapping("/workspace/favorites")
    public JsonNode favorites(HttpServletRequest request) {
        var result=json.createObjectNode(); var cards=result.putArray("products");
        for(var product:call(request,"GET","/api/product-favorites",null)) {
            var view=call(request,"GET","/api/products/"+product.path("id").asText()+"/purchase-view",null);
            cards.add(card(view));
        }
        return result;
    }
    @RequestMapping(value="/workspace/favorites/{reference}",method={RequestMethod.PUT,RequestMethod.DELETE})
    public JsonNode favorite(@PathVariable String reference,HttpServletRequest request) {
        id(reference); return call(request,request.getMethod(),"/api/product-favorites/"+reference,null);
    }
    @GetMapping("/workspace/benefits")
    public JsonNode benefits(HttpServletRequest request) {
        var out=json.createObjectNode();
        out.set("coupons",call(request,"GET","/api/coupons/mine",null));
        out.set("campaigns",call(request,"GET","/api/flash-sales",null));
        out.set("purchases",call(request,"GET","/api/flash-sales/orders",null)); return out;
    }
    @PostMapping("/workspace/benefits/{campaign}/purchase")
    public JsonNode purchase(@PathVariable String campaign,@RequestBody JsonNode body,HttpServletRequest request) {
        if(!campaign.matches("[0-9]{1,19}"))throw new ResponseStatusException(HttpStatus.BAD_REQUEST,"invalid campaign");
        confirm(body,"确认参加抢购");return call(request,"POST","/api/flash-sales/"+campaign+"/purchase",null);
    }
    @PostMapping("/workspace/benefits/orders/{reference}/{action}")
    public JsonNode flashAction(@PathVariable String reference,@PathVariable String action,@RequestBody JsonNode body,HttpServletRequest request) {
        id(reference);
        var phrase=Map.of("cancel","确认取消抢购订单","simulate-pay","确认本地模拟支付").get(action);
        if(phrase==null)throw new ResponseStatusException(HttpStatus.NOT_FOUND); confirm(body,phrase);
        return call(request,"POST","/api/flash-sales/orders/"+reference+"/"+action,null);
    }
    private static void confirm(JsonNode body,String phrase) {
        if(body.size()!=1||!phrase.equals(body.path("confirmation").asText()))
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST,"需要明确确认本次操作");
    }
    @RequestMapping(value="/workspace/support/{*rest}",method={RequestMethod.GET,RequestMethod.POST})
    public JsonNode support(@PathVariable String rest,@RequestBody(required=false) JsonNode body,HttpServletRequest request) {
        String method=request.getMethod(), path;
        if(rest.matches("/orders/[A-Za-z0-9_-]{1,80}/cases")&&method.equals("GET"))
            path="/api/after-sales/orders/"+rest.split("/")[2];
        else if(rest.matches("/cases/[A-Za-z0-9_-]{1,80}(/events)?")&&method.equals("GET"))path="/api/after-sales"+rest.substring(6);
        else if(rest.matches("/cases/[A-Za-z0-9_-]{1,80}/(cancel|return-shipment|wait-stock|conversion-preview)")&&method.equals("POST"))path="/api/after-sales"+rest.substring(6);
        else if(Set.of("/preview","/confirm","/conversion-confirm").contains(rest)&&method.equals("POST"))path="/api/after-sales"+rest;
        else if(rest.equals("/tickets"))path="/api/support/tickets";
        else if(rest.matches("/tickets/[A-Za-z0-9_-]{1,80}/events")&&method.equals("GET"))path="/api/support"+rest;
        else if(rest.matches("/tickets/[A-Za-z0-9_-]{1,80}/reply")&&method.equals("POST"))path="/api/support"+rest;
        else throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        return call(request,method,path+query(request,rest.equals("/tickets")?Set.of("offset","limit"):Set.of()),body);
    }
    private ObjectNode card(JsonNode view) {
        var product=view.path("product");var offer=view.path("offer");var out=json.createObjectNode();
        out.set("id",product.path("id"));out.set("title",product.path("title"));out.put("brand",product.path("brand").asText(""));
        out.put("category",product.path("categoryL3").asText(product.path("categoryL1").asText("unknown")));
        out.set("priceMinor",offer.path("priceMinor"));out.put("currency",offer.path("currency").asText("CNY"));
        out.set("available",offer.path("available"));out.set("priceKind",offer.path("kind"));
        out.put("purchasable",offer.path("canPurchase").asBoolean());return out;
    }
    public static JsonNode browserIds(JsonNode value) {
        if(value==null)return null;
        if(value.isArray()){value.forEach(BrowserBusinessController::browserIds);return value;}
        if(value instanceof ObjectNode object){
            var fields=new ArrayList<String>(); object.fieldNames().forEachRemaining(fields::add);
            for(String key:fields){var child=object.get(key);
                if(child.isIntegralNumber()&&(key.equals("id")||key.endsWith("Id")||Math.abs(child.asLong())>9007199254740991L))object.put(key,child.asText());
                else browserIds(child);
            }
        }
        return value;
    }
}
