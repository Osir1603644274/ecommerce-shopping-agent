package com.example.inventoryservice;

import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.http.HttpStatus;
import static com.example.inventoryservice.InventoryProtocol.*;

@RestController
@RequestMapping("/internal/inventory")
public class InventoryController {
    private final InventoryCommands commands;
    public InventoryController(InventoryCommands commands){this.commands=commands;}
    @PostMapping("/commands") public Receipt apply(@Valid @RequestBody Command command){
        if(command.commandId().startsWith("xa-reserve:"))throw new ResponseStatusException(HttpStatus.CONFLICT,"xa_command_requires_global_endpoint");
        try{return commands.apply(command.normalized());}
        catch(IllegalArgumentException invalid){throw new ResponseStatusException(HttpStatus.BAD_REQUEST,invalid.getMessage());}
    }
    @PostMapping("/xa-reservations") public Receipt reserveXa(@Valid @RequestBody Command command){
        if(!"RESERVE".equals(command.kind()) || !command.commandId().equals("xa-reserve:"+command.orderId()))
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST,"ordinary_xa_reserve_only");
        return commands.applyXa(command.normalized());
    }
    @GetMapping("/commands/{id}") public Receipt receipt(@PathVariable String id){
        return commands.receipt(id).orElseThrow(()->new ResponseStatusException(HttpStatus.NOT_FOUND));
    }
    @GetMapping("/stocks/{type}/{id}") public Stock stock(@PathVariable String type,@PathVariable Long id){
        return commands.stock(type,id).orElseThrow(()->new ResponseStatusException(HttpStatus.NOT_FOUND));
    }
    @PostMapping("/stocks/query") public java.util.List<Stock> stocks(@Valid @RequestBody StockQuery query){return commands.stocks(query);}
    @PostMapping("/stocks") public Stock createStock(@Valid @RequestBody Item item){return commands.createStock(item);}
}
