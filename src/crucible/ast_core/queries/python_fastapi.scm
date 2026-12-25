(decorated_definition
  (decorator
    (call
      function: (attribute
        object: (identifier) @route.receiver
        attribute: (identifier) @route.method)
      arguments: (argument_list) @route.args))
  definition: (function_definition
    name: (identifier) @route.handler
    parameters: (parameters) @route.params)) @route.node

(assignment
  left: (identifier) @router.var
  right: (call
    function: (identifier) @router.ctor
    arguments: (argument_list) @router.args))

(call
  function: (attribute
    object: (identifier) @mount.app
    attribute: (identifier) @mount.method)
  arguments: (argument_list) @mount.args) @mount.node

(class_definition
  name: (identifier) @model.name
  superclasses: (argument_list) @model.bases
  body: (block) @model.body) @model.node