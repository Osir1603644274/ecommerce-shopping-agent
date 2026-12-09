package com.example.locallife.browsercommerce;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.stereotype.Service;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.*;
import java.util.*;
import static com.example.locallife.browsercommerce.TransactionBackendClient.Failure;

/** Java is the single owner of previews, confirmation, recovery and receipts. */
@Service
public class TransactionCommandService {
    public record Caller(String userId,String scope,String accessToken,Map<String,String> headers) {}
    private final TransactionCommandStore store; private final TransactionBackendClient backend; private final ObjectMapper json;
    private final Clock clock;
    @org.springframework.beans.factory.annotation.Value("${local-life.browser.cart-enabled:false}")
    private boolean cartEnabled;
    @org.springframework.beans.factory.annotation.Autowired
    public TransactionCommandService(TransactionCommandStore store,TransactionBackendClient backend,ObjectMapper json){this(store,backend,json,Clock.systemUTC());}
    TransactionCommandService(TransactionCommandStore store,TransactionBackendClient backend,ObjectMapper json,Clock clock){this.store=store;this.backend=backend;this.json=json;this.clock=clock;}
    public static String scope(String owner,String binding){return digest(owner+"\n"+binding);}
    public JsonNode current(Caller caller){var command=store.current(caller.scope());return command==null?json.nullNode():checkout(authorize(caller,command));}
    public void dismiss(Caller caller){if(!store.dismiss(caller.scope()))throw new Failure(409,"交易结果待确认，请先回查",false);}

    public ObjectNode preview(Caller caller,String action,JsonNode input) {
        if(!Set.of("create_order","create_payment","cancel_order","create_refund").contains(action))throw new Failure(400,"未知交易动作",false);
        ObjectNode payload=json.createObjectNode(), preview;
        if(action.equals("create_order")) {
            long product=positive(input,"productId"), qty=positive(input,"quantity");
            if(qty>20)throw new Failure(422,"数量超出范围",false);
            payload.put("itemType","PRODUCT").put("itemId",product).put("quantity",qty);
            if(input.hasNonNull("userCouponId"))payload.put("userCouponId",identifier(input,"userCouponId"));else payload.putNull("userCouponId");
            preview=(ObjectNode)readPreview(caller,payload);
            if(!preview.path("itemType").asText().equals("PRODUCT") || preview.path("itemId").asLong()!=product || preview.path("quantity").asLong()!=qty
                    || !preview.path("unitPriceMinor").isIntegralNumber() || !preview.path("payableMinor").isIntegralNumber())
                throw new Failure(502,"预览与请求不一致",true);
            payload.set("expectedUnitPriceMinor",preview.get("unitPriceMinor"));payload.set("expectedPayableMinor",preview.get("payableMinor"));
            if(cartEnabled && input.path("cartCheckout").asBoolean(false))payload.put("cartCheckout",true);
        } else {
            String orderId=identifier(input,"orderId");payload.put("orderId",orderId);
            JsonNode order=call(caller,"GET","/api/orders/"+orderId,null,null,Duration.ofSeconds(5));
            if(action.equals("create_refund")){
                if(!input.path("items").isArray() || input.path("items").isEmpty() || input.path("items").size()>50 || input.path("reason").asText().isBlank() || input.path("reason").asText().length()>255)
                    throw new Failure(422,"退款明细或原因无效",false);
                ObjectNode request=json.createObjectNode();request.set("items",input.get("items").deepCopy());request.put("reason",input.path("reason").asText());
                preview=(ObjectNode)call(caller,"POST","/api/payments/orders/"+orderId+"/partial-refunds/preview",request,null,Duration.ofSeconds(5));
                if(!preview.path("amountMinor").isIntegralNumber() || preview.path("amountMinor").asLong()<0)throw new Failure(502,"退款预览金额无效",true);
                payload.setAll(request);payload.set("expectedAmountMinor",preview.get("amountMinor"));
                var titles=new HashMap<String,String>();for(var i:order.path("items"))titles.put(i.path("itemId").asText(),i.path("titleSnapshot").asText());
                var items=preview.putArray("refundItems");for(var i:preview.path("items")){var line=(ObjectNode)i.deepCopy();line.put("title",titles.getOrDefault(i.path("itemId").asText(),i.path("itemId").asText()));items.add(line);}
                preview.put("reason",request.path("reason").asText()).put("title","按明细申请退款");preview.set("payableMinor",preview.get("amountMinor"));
            } else {
                if(!order.path("status").asText().equals("PENDING_PAYMENT"))throw new Failure(409,"只有待支付订单可以执行该操作",false);
                preview=json.createObjectNode();preview.set("order",order);
            }
        }
        ObjectNode command=json.createObjectNode();String id="cfm-"+UUID.randomUUID().toString().replace("-","");
        command.put("id",id).put("owner",caller.userId()).put("scope",caller.scope()).put("action",action)
                .put("createdAt",clock.instant().toString()).put("expiresAt",clock.instant().plusSeconds(300).toString());
        command.set("payload",payload);command.set("preview",preview);
        // New ordinary orders use the existing confirmation ID as their sole key.
        // Refund/payment/cancellation records retain their established format.
        if(action.equals("create_refund"))command.put("idempotencyKey","java-"+UUID.randomUUID());
        else if(!action.equals("create_order"))command.putNull("idempotencyKey");
        command.put("digest",commandDigest(command));command.put("state","awaiting");
        if(!store.create(caller.scope(),command))throw new Failure(409,"上一笔交易结果待确认，请先回查",false);
        return checkout(command);
    }

    public ObjectNode confirmBrowser(Caller caller,String id){
        // The CSRF-protected browser button is explicit consent for this ID, not for the newest card.
        return confirm(caller,id,phrase(owned(caller,id).path("action").asText()));
    }
    public ObjectNode confirm(Caller caller,String id,String phrase){
        ObjectNode command=owned(caller,id);
        if(!phrase(command.path("action").asText()).equals(phrase))throw new Failure(422,"确认短语与交易不一致",false);
        if(!command.path("state").asText().equals("awaiting"))return checkout(command);
        if(!Instant.parse(command.path("expiresAt").asText()).isAfter(clock.instant()))throw new Failure(409,"确认已过期，请重新预览",false);
        // This persisted claim precedes every business effect. A crashed executor never grants a new POST.
        ObjectNode claimed=command.deepCopy();claimed.put("state","executing").put("confirmedAt",clock.instant().toString());
        if(!store.claim(caller.scope(),command,claimed)){
            ObjectNode latest=owned(caller,id);
            if(latest.path("state").asText().equals("awaiting"))throw new Failure(409,"确认卡已更新，请重新核对",false);
            return checkout(latest);
        }
        ObjectNode done=claimed.deepCopy();
        try {
            JsonNode result=executeWithRecovery(caller,claimed);
            done.put("state","succeeded");done.set("outcome",receipt(claimed,result));
        } catch(Failure failure) {
            boolean uncertain=failure.uncertain;
            done.put("state",uncertain?"unknown":"rejected");
            done.set("outcome",json.createObjectNode().put("status",uncertain?"unknown":"rejected").put("message",failure.getMessage()));
        } catch(RuntimeException failure){
            done.put("state","unknown");done.set("outcome",json.createObjectNode().put("status","unknown").put("message","交易结果待确认，请回查原交易"));
        }
        // A read-only reconciler can publish success while an executor waits. Never overwrite that receipt.
        if(!store.compareAndSet(claimed,done))return checkout(owned(caller,id));
        return checkout(done);
    }

    public ObjectNode reconcile(Caller caller,String id){
        ObjectNode command=owned(caller,id);String state=command.path("state").asText();
        if(Set.of("awaiting","succeeded","rejected").contains(state))return checkout(command);
        JsonNode result;
        try {result=query(caller,command);}catch(RuntimeException ignored){return checkout(command);}
        if(result==null)return checkout(command);
        ObjectNode done=command.deepCopy();done.put("state","succeeded");done.set("outcome",receipt(command,result));
        if(!store.compareAndSet(command,done))return checkout(owned(caller,id));
        return checkout(done);
    }

    JsonNode executeWithRecovery(Caller caller,ObjectNode command){
        if(command.path("action").asText().equals("create_order")){
            long deadline=System.nanoTime()+Duration.ofSeconds(10).toNanos();
            try{return execute(caller,command,remaining(deadline));}
            catch(Failure first){if(!first.uncertain)throw first;}
            try{return execute(caller,command,remaining(deadline));}
            catch(RuntimeException replay){throw new Failure(503,"交易结果待确认；原命令已保留，请回查",true);}
        }
        // Preserve the existing payment/cancellation/refund query-before-replay path.
        try{return execute(caller,command,Duration.ofSeconds(5));}catch(Failure first){if(!first.uncertain)throw first;}
        for(int attempt=0;attempt<2;attempt++){
            JsonNode found=null;
            try{found=query(caller,command);}catch(Failure e){if(!e.uncertain)throw e;}
            if(found!=null)return found;if(attempt==1)break;
            try{return execute(caller,command,Duration.ofSeconds(5));}
            catch(Failure replay){if(!replay.uncertain){try{found=query(caller,command);}catch(RuntimeException ignored){}if(found!=null)return found;throw replay;}}
        }
        throw new Failure(503,"交易结果待确认，请回查原交易",true);
    }
    private Duration remaining(long deadline){long ns=deadline-System.nanoTime();if(ns<=0)throw new Failure(503,"下单恢复超时",true);return Duration.ofNanos(Math.min(ns,Duration.ofSeconds(5).toNanos()));}
    private JsonNode execute(Caller c,ObjectNode command,Duration timeout){
        String action=command.path("action").asText(), key=idempotencyKey(command);
        ObjectNode payload=(ObjectNode)command.path("payload").deepCopy();
        if(action.equals("create_order")){
            if(payload.path("cartCheckout").asBoolean(false)){
                payload.remove("cartCheckout");ObjectNode cart=json.createObjectNode(), item=json.createObjectNode();
                for(String f:List.of("itemType","itemId","quantity","expectedUnitPriceMinor"))item.set(f,payload.get(f));
                cart.putArray("items").add(item);cart.set("userCouponId",payload.get("userCouponId"));cart.set("expectedPayableMinor",payload.get("expectedPayableMinor"));
                return call(c,"POST","/api/orders/cart",cart,key,timeout);
            }
            return call(c,"POST","/api/orders",payload,key,timeout);
        }
        String order=payload.path("orderId").asText();payload.remove("orderId");
        return switch(action){
            case "create_payment" -> call(c,"POST","/api/payments/orders/"+order,null,null,timeout);
            case "cancel_order" -> call(c,"POST","/api/orders/"+order+"/cancel",null,null,timeout);
            case "create_refund" -> call(c,"POST","/api/payments/orders/"+order+"/partial-refunds",payload,key,timeout);
            default -> throw new Failure(400,"未知交易动作",false);
        };
    }
    private JsonNode query(Caller c,ObjectNode command){
        String action=command.path("action").asText(),order=command.path("payload").path("orderId").asText(),key=idempotencyKey(command);
        String path=switch(action){case "create_order"->"/api/orders/by-idempotency-key/"+key;case "create_payment"->"/api/payments/orders/"+order;case "create_refund"->"/api/payments/orders/"+order+"/partial-refunds/by-key/"+key;default->"/api/orders/"+order;};
        try{
            JsonNode result=call(c,"GET",path,null,null,Duration.ofSeconds(5));
            if(!action.equals("cancel_order"))return result;
            if(result.path("status").asText().equals("CANCELLED"))return result;
            if(result.path("status").asText().equals("PENDING_PAYMENT"))return null;
            throw new Failure(409,"订单当前状态不允许取消",false);
        }catch(Failure f){if(f.status==404&&!action.equals("cancel_order"))return null;throw f;}
    }
    private String idempotencyKey(ObjectNode command){
        // Presence matters: never reinterpret a persisted legacy key or mutate
        // its digest. Only new ordinary commands omit this field entirely.
        if(command.has("idempotencyKey"))return command.path("idempotencyKey").isTextual()?command.path("idempotencyKey").asText():null;
        return command.path("action").asText().equals("create_order")?command.path("id").asText():null;
    }
    private JsonNode call(Caller c,String method,String path,JsonNode body,String key,Duration timeout){return backend.request(method,path,c.accessToken(),body,key,c.headers(),timeout);}
    private JsonNode readPreview(Caller caller,JsonNode payload){
        // This endpoint quotes only. Keep its existing one transient retry, before saving any command.
        try{return call(caller,"POST","/api/orders/preview",payload,null,Duration.ofSeconds(5));}
        catch(Failure first){if(!first.uncertain)throw first;}
        return call(caller,"POST","/api/orders/preview",payload,null,Duration.ofSeconds(5));
    }
    private ObjectNode owned(Caller caller,String id){
        if(id==null || !id.matches("cfm-[A-Za-z0-9_-]{10,64}"))throw new Failure(422,"确认编号无效",false);
        // Read-only recovery and receipts survive a newer preview. Only claim() needs current == id.
        return authorize(caller,store.load(id));
    }
    private ObjectNode authorize(Caller c,ObjectNode value){
        if(value==null)throw new Failure(404,"确认记录不存在或已过期",false);
        if(!value.path("owner").asText().equals(c.userId())||!value.path("scope").asText().equals(c.scope()))throw new Failure(403,"确认记录不属于当前会话",false);
        if(!value.path("digest").asText().equals(commandDigest(value)))throw new Failure(409,"确认内容校验失败",false);
        return value;
    }
    static String commandDigest(ObjectNode value){ObjectNode copy=value.deepCopy();copy.remove(List.of("digest","state","confirmedAt","outcome"));return digest(copy.toString());}
    static String digest(String text){try{return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8)));}catch(Exception e){throw new IllegalStateException(e);}}
    public static String phrase(String action){return switch(action){case "create_order"->"确认下单";case "cancel_order"->"确认取消订单";case "create_payment"->"确认发起支付";case "create_refund"->"确认申请退款";default->throw new Failure(400,"未知交易动作",false);};}
    private ObjectNode receipt(ObjectNode command,JsonNode result){ObjectNode value=json.createObjectNode().put("action",command.path("action").asText()).put("confirmationId",command.path("id").asText());value.set("result",result);return value;}
    private ObjectNode checkout(ObjectNode command){
        String action=command.path("action").asText(),state=command.path("state").asText();
        ObjectNode proposal=json.createObjectNode().put("status","confirmation_required").put("action",action).put("confirmationId",command.path("id").asText())
                .put("expiresAt",command.path("expiresAt").asText()).put("confirmationPhrase",phrase(action)).put("message","请核对预览，点击确认后才会执行交易");
        proposal.set("preview",command.get("preview"));
        ObjectNode out=json.createObjectNode();out.set("proposal",proposal);out.put("pending",state.equals("executing")||state.equals("unknown"));
        out.set("outcome",command.has("outcome")?command.get("outcome"):json.nullNode());return out;
    }
    private long positive(JsonNode body,String field){
        JsonNode n=body.path(field);
        // Browser IDs are decimal strings to avoid JavaScript's integer precision limit.
        if(n.isTextual() && n.asText().matches("[1-9][0-9]{0,18}")){
            try{return Long.parseLong(n.asText());}catch(NumberFormatException ignored){}
        }
        if(!n.isIntegralNumber()||!n.canConvertToLong()||n.asLong()<1)throw new Failure(422,field+" 无效",false);return n.asLong();
    }
    private String identifier(JsonNode body,String field){String value=body.path(field).asText();if(!value.matches("[A-Za-z0-9_-]{1,80}"))throw new Failure(422,field+" 无效",false);return value;}
}
