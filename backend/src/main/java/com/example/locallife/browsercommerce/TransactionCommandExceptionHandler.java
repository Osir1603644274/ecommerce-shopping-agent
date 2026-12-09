package com.example.locallife.browsercommerce;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import java.util.Map;

@RestControllerAdvice
public class TransactionCommandExceptionHandler {
    @ExceptionHandler(TransactionBackendClient.Failure.class)
    public ResponseEntity<Map<String,Object>> handle(TransactionBackendClient.Failure failure){
        var response=ResponseEntity.status(failure.status);
        if(failure.status==429&&failure.retryAfter!=null)response.header("Retry-After",failure.retryAfter);
        return response.body(Map.of("detail",failure.getMessage(),"message",failure.getMessage(),"uncertain",failure.uncertain));
    }
}
