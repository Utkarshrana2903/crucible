(call_expression
  function: (selector_expression
    operand: (identifier) @route.receiver
    field: (field_identifier) @route.method)
  arguments: (argument_list) @route.args) @route.node

(short_var_declaration
  left: (expression_list (identifier) @group.var)
  right: (expression_list
    (call_expression
      function: (selector_expression
        operand: (identifier) @group.parent
        field: (field_identifier) @group.method)
      arguments: (argument_list) @group.args)))

(type_spec
  name: (type_identifier) @model.name
  type: (struct_type) @model.body) @model.node