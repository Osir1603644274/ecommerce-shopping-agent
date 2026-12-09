package com.example.locallife.browsercommerce;

import com.example.locallife.common.ApiResponse;
import com.fasterxml.jackson.databind.JsonNode;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;
import java.util.Map;
import static com.example.locallife.browsercommerce.TransactionBackendClient.Failure;

/** Authenticated adapter entry; no direct model tool receives credentials or commands. */
@RestController
@RequestMapping("/api/transaction-commands")
public class AgentTransactionController {
    private final TransactionCommandService commands;
    public AgentTransactionController(TransactionCommandService commands){this.commands=commands;}
    @PostMapping("/{operation}") public ApiResponse<JsonNode> operate(@PathVariable String operation,@RequestBody JsonNode body,
            HttpServletRequest request,Authentication authentication){
        if(authentication==null)throw new Failure(401,"需要登录",false);
        JsonNode ctx=body.path("context");
        if(!ctx.path("sessionId").isTextual()||ctx.path("sessionId").asText().isBlank()||ctx.path("sessionId").asText().length()>256
                ||!ctx.path("taskId").isTextual()||ctx.path("taskId").asText().isBlank()||ctx.path("taskId").asText().length()>256||!ctx.path("taskRevision").isIntegralNumber()||!ctx.path("taskRevision").canConvertToLong()||ctx.path("taskRevision").asLong()<0
                ||!ctx.path("candidateScopeId").isTextual()||ctx.path("candidateScopeId").asText().isBlank()||ctx.path("candidateScopeId").asText().length()>256)
            throw new Failure(422,"缺少交易任务上下文",false);
        String authorization=request.getHeader("Authorization");
        if(authorization==null||!authorization.startsWith("Bearer "))throw new Failure(401,"需要登录",false);
        String binding=com.fasterxml.jackson.databind.node.JsonNodeFactory.instance.arrayNode().add(ctx.path("sessionId").asText())
                .add(ctx.path("taskId").asText()).add(ctx.path("taskRevision").asLong()).add(ctx.path("candidateScopeId").asText()).toString();
        var caller=new TransactionCommandService.Caller(authentication.getName(),TransactionCommandService.scope(authentication.getName(),"agent:"+binding),authorization.substring(7),Map.of());
        JsonNode result=switch(operation){
            case "preview" -> commands.preview(caller,"create_order",body.path("input"));
            case "payment-preview" -> commands.preview(caller,"create_payment",body.path("input"));
            case "cancel-preview" -> commands.preview(caller,"cancel_order",body.path("input"));
            case "refund-preview" -> commands.preview(caller,"create_refund",body.path("input"));
            case "confirm" -> commands.confirm(caller,body.path("confirmationId").asText(),body.path("confirmationPhrase").asText());
            case "reconcile" -> commands.reconcile(caller,body.path("confirmationId").asText());
            case "current" -> {var value=commands.current(caller);yield value.isNull()?com.fasterxml.jackson.databind.node.JsonNodeFactory.instance.objectNode():value;}
            default -> throw new Failure(404,"未知交易入口",false);
        };
        return ApiResponse.ok(result);
    }
}
