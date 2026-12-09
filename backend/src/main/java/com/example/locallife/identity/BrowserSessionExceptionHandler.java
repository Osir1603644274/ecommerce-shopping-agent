package com.example.locallife.identity;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import java.util.Map;

@RestControllerAdvice
class BrowserSessionExceptionHandler {
    @ExceptionHandler(BrowserSessionFailure.class)
    ResponseEntity<Map<String,String>> failure(BrowserSessionFailure error) {
        return ResponseEntity.status(error.status()).body(Map.of("detail", error.getMessage()));
    }
}
